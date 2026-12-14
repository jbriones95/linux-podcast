import errno
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from postcast.download_errors import DownloadError, classify_download_error
from postcast.downloader import DownloadManager, download_filename


class DownloadErrorTests(unittest.TestCase):
    def test_classifies_http_errors(self):
        http_error = urllib.error.HTTPError("url", 404, "missing", {}, None)
        error = classify_download_error(http_error)
        http_error.close()
        self.assertEqual(error, DownloadError("http", "HTTP error 404.", False))

    def test_classifies_retryable_network_errors(self):
        error = classify_download_error(
            urllib.error.URLError("connection refused")
        )
        self.assertEqual(error.kind, "network")
        self.assertTrue(error.retryable)

    def test_classifies_disk_space_errors(self):
        error = classify_download_error(
            OSError(errno.ENOSPC, "No space left on device")
        )
        self.assertEqual(error, DownloadError(
            "disk-space", "Not enough free space for download."
        ))

    def test_classifies_invalid_urls(self):
        error = classify_download_error(ValueError("bad URL"))
        self.assertEqual(error.kind, "invalid-url")


class _Handler(BaseHTTPRequestHandler):
    hits = {}
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _hit(self):
        type(self).hits[self.path] = type(self).hits.get(self.path, 0) + 1

    def do_GET(self):  # noqa: N802 (stdlib naming)
        self._hit()
        if self.path == "/ok.mp3":
            body = b"hello audio"
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/trunc.mp3":
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", "10000")
            self.end_headers()
            self.wfile.write(b"x" * 4000)
            self.wfile.flush()
            self.connection.close()
        elif self.path == "/missing.mp3":
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/range.mp3" and self.headers.get("Range"):
            self.send_response(416)
            self.send_header("Content-Range", "bytes */5")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(400)
            self.send_header("Content-Length", "0")
            self.end_headers()


def _manager(tmp):
    manager = object.__new__(DownloadManager)
    manager.directory = Path(tmp)
    manager.db = None
    manager._lock = threading.Lock()
    manager._cancel_flags = set()
    manager._callbacks = {}
    manager._progress_pending = {}
    manager._progress_timers = set()
    manager._stop_event = threading.Event()
    return manager


class DownloaderIntegrationTests(unittest.TestCase):
    def setUp(self):
        _Handler.hits = {}
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _url(self, name):
        return f"http://127.0.0.1:{self.port}/{name}"

    def test_filename_includes_episode_identity_and_safe_extension(self):
        first = download_filename("https://x.test/ep.mp3", "Daily News", 7)
        second = download_filename("https://x.test/ep.mp3", "Daily News", 8)
        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith("-7.mp3"))
        self.assertTrue(
            download_filename("https://x.test/evil.sh", "Show", 1).endswith(".mp3")
        )
        self.assertNotIn("/", download_filename("https://x.test/a.mp3", "../../etc/passwd", 1))

    def test_complete_download_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "ep.mp3"
            completed, error = _manager(tmp)._download(1, self._url("ok.mp3"), dest)
            self.assertEqual(completed, dest)
            self.assertEqual(dest.read_bytes(), b"hello audio")

    def test_truncated_download_is_not_marked_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "ep.mp3"
            completed, error = _manager(tmp)._download(1, self._url("trunc.mp3"), dest)
            self.assertIsNone(completed)
            self.assertEqual(error.kind, "network")
            self.assertTrue(error.retryable)
            self.assertFalse(dest.exists())
            self.assertTrue(dest.with_suffix(".part").exists())

    def test_non_retryable_error_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "ep.mp3"
            completed, error = _manager(tmp)._download(1, self._url("missing.mp3"), dest)
            self.assertIsNone(completed)
            self.assertEqual(error.kind, "http")
            self.assertFalse(error.retryable)
            self.assertEqual(_Handler.hits.get("/missing.mp3"), 1)

    def test_416_with_complete_partial_finalizes_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "ep.mp3"
            dest.with_suffix(".part").write_bytes(b"12345")
            completed, error = _manager(tmp)._download(1, self._url("range.mp3"), dest)
            self.assertEqual(completed, dest)
            self.assertEqual(dest.read_bytes(), b"12345")



if __name__ == "__main__":
    unittest.main()
