import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib

from .config import USER_AGENT, artwork_cache_dir
from .netfetch import fetch_bytes, is_http_url

logger = logging.getLogger(__name__)

MAX_ARTWORK_BYTES = 8 * 1024 * 1024
MAX_CACHED_TEXTURES = 48
FAILURE_TTL_SECONDS = 3600


class ArtworkCache:
    """Download and decode artwork away from the GTK main loop."""

    def __init__(self):
        self._mem = OrderedDict()
        self._pending = {}
        self._failed = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="postcast-art")
        self.dir = artwork_cache_dir()

    def load(self, url, size, on_ready):
        """Call on_ready(texture|None) on the GTK main thread."""
        if not url or not is_http_url(url):
            GLib.idle_add(on_ready, None)
            return
        key = (url, int(size))
        with self._lock:
            if key in self._mem:
                self._mem.move_to_end(key)
                texture = self._mem[key]
                GLib.idle_add(on_ready, texture)
                return
            failed_at = self._failed.get(key)
            if failed_at is not None and time.time() - failed_at < FAILURE_TTL_SECONDS:
                GLib.idle_add(on_ready, None)
                return
            if failed_at is not None:
                del self._failed[key]
            if key in self._pending:
                self._pending[key].append(on_ready)
                return
            self._pending[key] = [on_ready]

        source = self._source_path(url)
        if source.exists():
            self._executor.submit(self._decode_worker, source, size, key)
        elif self._legacy_path(url, size).exists():
            self._executor.submit(self._decode_worker, self._legacy_path(url, size), size, key)
        else:
            self._executor.submit(self._fetch_worker, url, source, size, key)

    def _source_path(self, url):
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return self.dir / f"{digest}.source"

    def cached_uri(self, url):
        if not url:
            return ""
        source = self._source_path(url)
        if source.exists():
            return Gio.File.new_for_path(str(source)).get_uri()
        return ""

    def _legacy_path(self, url, size):
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return self.dir / f"{digest}-{size}.png"

    def _fetch_worker(self, url, source, size, key):
        try:
            data, _ = fetch_bytes(
                url, MAX_ARTWORK_BYTES, timeout=20,
                headers={"User-Agent": USER_AGENT},
            )
            source.parent.mkdir(parents=True, exist_ok=True)
            temporary = source.with_suffix(f".{threading.get_ident()}.tmp")
            temporary.write_bytes(data)
            os.replace(temporary, source)
            self._decode_worker(source, size, key)
        except Exception:
            logger.debug("Artwork fetch failed for %s", key[0], exc_info=True)
            self._finish(key, None, failed=True)

    def _decode_worker(self, source, size, key):
        try:
            pixbuf = self._decode_pixbuf(source, size)
        except Exception:
            pixbuf = None
        self._finish(key, pixbuf)

    def _finish(self, key, pixbuf, failed=False):
        def deliver():
            with self._lock:
                callbacks = self._pending.pop(key, [])
            texture = None
            failed_result = failed
            if pixbuf is not None:
                try:
                    texture = Gdk.Texture.new_for_pixbuf(pixbuf)
                except Exception:
                    logger.exception("Could not create artwork texture")
                    failed_result = True
                else:
                    failed_result = False
                    with self._lock:
                        self._mem[key] = texture
                        self._mem.move_to_end(key)
                        while len(self._mem) > MAX_CACHED_TEXTURES:
                            self._mem.popitem(last=False)
            if failed_result:
                with self._lock:
                    self._failed[key] = time.time()
            for callback in callbacks:
                try:
                    callback(texture)
                except Exception:
                    logger.exception("Artwork callback failed")
            return GLib.SOURCE_REMOVE

        GLib.idle_add(deliver)

    @staticmethod
    def _decode_pixbuf(path, size):
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
        side = min(pixbuf.get_width(), pixbuf.get_height())
        x = (pixbuf.get_width() - side) // 2
        y = (pixbuf.get_height() - side) // 2
        pixbuf = pixbuf.new_subpixbuf(x, y, side, side)
        return pixbuf.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)

    def clear(self):
        with self._lock:
            self._mem.clear()
            self._failed.clear()
        try:
            for path in self.dir.glob("*"):
                path.unlink()
        except OSError:
            pass

    def close(self):
        self._executor.shutdown(wait=False, cancel_futures=True)
