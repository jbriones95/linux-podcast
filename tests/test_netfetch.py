import unittest
import urllib.request

from postcast.netfetch import (
    _SafeRedirectHandler,
    is_http_url,
    is_local_or_private_host,
    redact_url,
)


class NetfetchTests(unittest.TestCase):
    def test_is_http_url(self):
        self.assertTrue(is_http_url("https://example.test/feed.xml"))
        self.assertTrue(is_http_url("http://192.168.1.5/feed.xml"))
        self.assertFalse(is_http_url("file:///tmp/feed.xml"))
        self.assertFalse(is_http_url("ftp://example.test/feed"))
        self.assertFalse(is_http_url(""))
        self.assertFalse(is_http_url(None))

    def test_local_or_private_host(self):
        for host in ("localhost", "127.0.0.1", "192.168.1.5", "10.0.0.2", "fe80::1"):
            self.assertTrue(is_local_or_private_host(host), host)
        self.assertFalse(is_local_or_private_host("example.test"))
        self.assertFalse(is_local_or_private_host("8.8.8.8"))

    def test_redirect_policy(self):
        handler = _SafeRedirectHandler()

        def redirect(old, new):
            req = urllib.request.Request(old)
            return handler.redirect_request(req, None, 302, "Found", {}, new)

        # https -> http downgrade is blocked
        self.assertIsNone(redirect("https://example.test/a", "http://example.test/b"))
        # non-http(s) targets are blocked
        self.assertIsNone(redirect("https://example.test/a", "file:///etc/passwd"))
        self.assertIsNone(redirect("https://example.test/a", "ftp://example.test/b"))
        # public -> private redirect is blocked
        self.assertIsNone(
            redirect("https://example.test/a", "https://192.168.1.5/secret")
        )
        # ordinary https -> https redirect is allowed
        self.assertIsNotNone(
            redirect("https://example.test/a", "https://cdn.example.test/b")
        )

    def test_redact_url_strips_query_and_credentials(self):
        self.assertEqual(
            redact_url("https://user:secret@example.test/feed.xml?token=abc"),
            "https://example.test/feed.xml",
        )


if __name__ == "__main__":
    unittest.main()
