import logging
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
from pathlib import Path

from .config import USER_AGENT, safe_unlink
from .download_errors import DownloadError, classify_download_error
from .netfetch import open_http, redact_url

try:
    from gi.repository import GLib
except Exception:  # allows headless unit tests of the pure download logic
    class _GLibStub:
        SOURCE_REMOVE = False

        @staticmethod
        def idle_add(callback, *args):
            callback(*args)
            return False

        @staticmethod
        def timeout_add(_ms, callback, *args):
            callback(*args)
            return False

    GLib = _GLibStub()

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac"}
_ALLOWED_CONTENT_TYPES = {
    "application/octet-stream", "application/ogg", "application/mp4",
    "video/mp4", "video/mpeg",
}
DISK_RESERVE_BYTES = 256 * 1024 * 1024


class _InvalidContent(Exception):
    pass


class _TruncatedDownload(Exception):
    pass


class _RestartDownload(Exception):
    pass


class _Cancelled(Exception):
    pass


class _Shutdown(Exception):
    pass


def slugify(text):
    text = re.sub(r"[^\w\s-]", "", text or "")
    text = re.sub(r"\s+", "-", text.strip())
    return text[:100].lower()


def audio_extension(url):
    suffix = Path(urllib.parse.urlparse(url or "").path).suffix.lower()
    return suffix if suffix in AUDIO_EXTENSIONS else ".mp3"


def download_filename(url, title, episode_id=None):
    safe = slugify(title)[:60] or "episode"
    identity = f"-{episode_id}" if episode_id is not None else ""
    return f"{safe}{identity}{audio_extension(url)}"


def _parse_content_range(value):
    """Return (start, total) for 'bytes a-b/total' or 'bytes */total'."""
    if not value:
        return None, None
    match = re.match(r"bytes\s+(?:(\d+)-\d+|\*)/(\d+|\*)", value.strip())
    if not match:
        return None, None
    start = int(match.group(1)) if match.group(1) is not None else None
    total = None if match.group(2) == "*" else int(match.group(2))
    return start, total


class DownloadManager:
    """Sequential background downloader with per-file progress callbacks."""

    def __init__(self, directory: Path, db=None):
        self.directory = Path(directory)
        self.db = db
        self.directory.mkdir(parents=True, exist_ok=True)
        self._queue = []
        self._lock = threading.Lock()
        self._current = None  # episode_id currently downloading
        self._cancel_flags = set()
        self._progress_pending = {}
        self._progress_timers = set()
        self._callbacks = {}
        self._stop_event = threading.Event()
        if self.db is not None:
            self.db.reconcile_download_jobs()
        self.worker = threading.Thread(target=self._run, daemon=True, name="postcast-download")
        self.worker.start()
        if self.db is not None:
            with self._lock:
                for job in self.db.download_jobs(statuses=("queued",)):
                    self._queue.append(self._job_item(job))

    # ------- public API (thread-safe) -------
    def enqueue(self, episode_id, audio_url, title, podcast_title, destination_dir=None):
        if self._stop_event.is_set():
            return False
        with self._lock:
            if self._stop_event.is_set():
                return False
            if self._current == episode_id or any(
                item["episode_id"] == episode_id for item in self._queue
            ):
                return False
            directory = Path(destination_dir or (self.directory / self._slug(podcast_title)))
            destination = directory / self._filename(audio_url, title, episode_id)
            partial = destination.with_suffix(".part")
            if self.db is not None:
                existing = self.db.download_job(episode_id)
                if (
                    existing is not None
                    and existing["status"] == "failed"
                    and existing["url"] != audio_url
                ):
                    # Stale partial belongs to a different file version; drop it.
                    safe_unlink(existing["partial_path"])
            if self.db is not None and not self.db.enqueue_download(
                episode_id, audio_url, destination, partial
            ):
                return False
            self._cancel_flags.discard(episode_id)
            self._queue.append({
                "episode_id": episode_id,
                "url": audio_url,
                "title": title,
                "podcast": podcast_title,
                "dir": directory,
                "destination": destination,
                "partial": partial,
            })
        return True

    def is_queued_or_active(self, episode_id):
        with self._lock:
            if self._current == episode_id:
                return True
            return any(item["episode_id"] == episode_id for item in self._queue)

    def state(self, episode_id):
        with self._lock:
            if self._current == episode_id:
                return "downloading"
            if any(item["episode_id"] == episode_id for item in self._queue):
                return "queued"
        if self.db is not None:
            job = self.db.download_job(episode_id)
            return job["status"] if job is not None else None
        return None

    def cancel(self, episode_id):
        job = self.db.download_job(episode_id) if self.db is not None else None
        with self._lock:
            self._cancel_flags.add(episode_id)
            self._queue = [i for i in self._queue if i["episode_id"] != episode_id]
        if self.db is not None:
            self.db.remove_download_job(episode_id)
        if job:
            partial = Path(job["partial_path"])
            if partial.suffix == ".part":
                safe_unlink(partial, allowed_root=self.directory)

    def active_id(self):
        with self._lock:
            return self._current

    def shutdown(self, timeout=35):
        """Stop accepting work while preserving jobs for restart recovery."""
        with self._lock:
            self._queue.clear()
        self._stop_event.set()
        self.worker.join(timeout=timeout)

    # ------- internals -------
    def _run(self):
        while not self._stop_event.is_set():
            with self._lock:
                if self._queue:
                    current = self._queue.pop(0)
                else:
                    current = None
            if current is None:
                self._stop_event.wait(0.2)
                continue

            episode_id = current["episode_id"]
            with self._lock:
                self._current = episode_id
            if self.db is not None:
                self.db.update_download_job(episode_id, status="downloading", attempts=1)

            self._emit("download-started", episode_id)

            dest = current.get("destination") or (
                current["dir"] / self._filename(current["url"], current["title"], episode_id)
            )
            current["dir"].mkdir(parents=True, exist_ok=True)
            completed, error = self._download(episode_id, current["url"], dest)

            with self._lock:
                self._current = None
                self._cancel_flags.discard(episode_id)

            if completed is not None:
                if self.db is not None:
                    self.db.remove_download_job(episode_id)
                self._emit("download-finished", episode_id, dest)
            else:
                if self.db is not None and error.kind != "cancelled":
                    self.db.update_download_job(
                        episode_id,
                        status="failed",
                        error_kind=error.kind,
                        error_message=error.message,
                    )
                self._emit("download-failed", episode_id, error)

    def _download(self, episode_id, url, dest):
        temppath = dest.with_suffix(".part")
        last_error = None
        for attempt in range(3):
            try:
                self._attempt(episode_id, url, dest, temppath)
                return dest, None
            except _Cancelled:
                temppath.unlink(missing_ok=True)
                return None, DownloadError("cancelled", "Download cancelled.")
            except _Shutdown:
                return None, DownloadError(
                    "shutdown", "Download paused for application shutdown."
                )
            except _InvalidContent:
                temppath.unlink(missing_ok=True)
                return None, DownloadError(
                    "invalid-content", "The server did not return an audio file."
                )
            except _RestartDownload:
                last_error = DownloadError(
                    "network", "Download restarted from the beginning.", True
                )
            except _TruncatedDownload:
                last_error = DownloadError(
                    "network", "Download was truncated; resuming.", True
                )
                logger.warning(
                    "Truncated download for episode %s from %s",
                    episode_id, redact_url(url),
                )
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and temppath.exists():
                    _, total = _parse_content_range(exc.headers.get("Content-Range"))
                    if total is not None and temppath.stat().st_size == total:
                        try:
                            exc.close()
                        except Exception:
                            pass
                        temppath.replace(dest)
                        return dest, None
                    temppath.unlink(missing_ok=True)
                    last_error = DownloadError(
                        "network", "Resume point rejected; restarting download.", True
                    )
                else:
                    last_error = self._classify_error(exc)
                    logger.warning(
                        "Download failed (HTTP %s) for episode %s from %s",
                        exc.code, episode_id, redact_url(url),
                    )
                try:
                    exc.close()
                except Exception:
                    pass
            except Exception as exc:
                last_error = self._classify_error(exc)
                if last_error.kind in ("http", "network"):
                    logger.warning(
                        "Download failed for episode %s from %s: %s",
                        episode_id, redact_url(url), last_error.message,
                    )
                else:
                    logger.exception(
                        "Download attempt failed for episode %s", episode_id
                    )
            if not last_error.retryable or attempt >= 2:
                return None, last_error
            if self._stop_event.wait(1 << attempt):
                return None, last_error
        return None, last_error or DownloadError("unknown", "Download failed.")

    def _attempt(self, episode_id, url, dest, temppath):
        start = temppath.stat().st_size if temppath.exists() else 0
        headers = {"User-Agent": USER_AGENT}
        if start:
            headers["Range"] = f"bytes={start}-"
            if self.db is not None:
                job = self.db.download_job(episode_id)
                if job is not None and job.get("etag"):
                    headers["If-Range"] = job["etag"]
        with open_http(url, headers=headers, timeout=30) as resp:
            raw_type = resp.headers.get("Content-Type")
            if raw_type:
                media_type = raw_type.split(";")[0].strip().lower()
                if not (
                    media_type.startswith("audio/")
                    or media_type in _ALLOWED_CONTENT_TYPES
                ):
                    raise _InvalidContent(media_type)
            code = resp.getcode()
            resumed = start > 0 and code == 206
            range_start, range_total = _parse_content_range(
                resp.headers.get("Content-Range")
            )
            if resumed and range_start is not None and range_start != start:
                temppath.unlink(missing_ok=True)
                raise _RestartDownload()
            if not resumed:
                start = 0
            if resumed and range_total is not None:
                total = range_total
            else:
                total = int(resp.headers.get("Content-Length") or 0) + start
            dest.parent.mkdir(parents=True, exist_ok=True)
            if total and shutil.disk_usage(dest.parent).free < (total - start) + DISK_RESERVE_BYTES:
                raise OSError("Not enough free space for download")
            if self.db is not None:
                validators = {}
                if resp.headers.get("ETag"):
                    validators["etag"] = resp.headers["ETag"]
                if resp.headers.get("Last-Modified"):
                    validators["last_modified"] = resp.headers["Last-Modified"]
                if validators:
                    self.db.update_download_job(episode_id, **validators)
            mode = "ab" if resumed else "wb"
            done = start
            last_db_update = 0.0
            last_space_check = done
            with open(temppath, mode) as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if self._stop_event.is_set():
                        raise _Shutdown()
                    if self._is_cancelled(episode_id):
                        raise _Cancelled()
                    fh.write(chunk)
                    done += len(chunk)
                    if done - last_space_check >= 1024 * 1024:
                        last_space_check = done
                        if shutil.disk_usage(dest.parent).free < DISK_RESERVE_BYTES:
                            raise OSError("Not enough free space for download")
                    now = time.monotonic()
                    if self.db is not None and now - last_db_update >= 1.0:
                        last_db_update = now
                        self.db.update_download_job(
                            episode_id,
                            bytes_downloaded=done,
                            total_bytes=total or None,
                        )
                    if total:
                        self._emit("download-progress", episode_id, done / total)
            if self._is_cancelled(episode_id):
                raise _Cancelled()
            if total and done != total:
                raise _TruncatedDownload()
            if self.db is not None:
                self.db.update_download_job(
                    episode_id, bytes_downloaded=done, total_bytes=total or None
                )
            temppath.replace(dest)

    @staticmethod
    def _classify_error(exc):
        return classify_download_error(exc)

    def _is_cancelled(self, episode_id):
        with self._lock:
            return episode_id in self._cancel_flags

    @staticmethod
    def _job_item(job):
        destination = Path(job["destination_path"])
        return {
            "episode_id": job["episode_id"],
            "url": job["url"],
            "title": job["title"],
            "podcast": job["podcast_title"],
            "dir": destination.parent,
            "destination": destination,
            "partial": Path(job["partial_path"]),
        }

    def _filename(self, url, title, episode_id=None):
        return download_filename(url, title, episode_id)

    @staticmethod
    def _slug(text):
        return slugify(text) or "podcast"

    def _emit(self, signal, *args):
        if signal == "download-progress":
            episode_id, progress = args
            with self._lock:
                self._progress_pending[episode_id] = progress
                if episode_id in self._progress_timers:
                    return
                self._progress_timers.add(episode_id)
            GLib.timeout_add(100, self._deliver_progress, episode_id)
            return
        GLib.idle_add(self._deliver, signal, args)

    def _deliver_progress(self, episode_id):
        with self._lock:
            progress = self._progress_pending.pop(episode_id, None)
        if progress is not None:
            for cb in self._callbacks.get("download-progress", []):
                try:
                    cb(episode_id, progress)
                except Exception:
                    logger.exception("Download progress callback failed")
        with self._lock:
            if episode_id in self._progress_pending:
                return True
            self._progress_timers.discard(episode_id)
        return GLib.SOURCE_REMOVE

    def _deliver(self, signal, args):
        for cb in self._callbacks.get(signal, []):
            try:
                cb(*args)
            except Exception:
                logger.exception("Download callback failed")

    def connect(self, signal, cb):
        self._callbacks.setdefault(signal, []).append(cb)
