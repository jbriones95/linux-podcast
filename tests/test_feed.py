import importlib.util
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
from pathlib import Path

from postcast.feed import (
    _duration_to_seconds,
    _get_artwork,
    discover_feed_url,
    fetch_feed,
    fetch_feed_or_discover,
    normalize_feed_url,
    resolve_audio_url,
)


FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
    <channel>
      <title>Example Show</title>
      <language>en-us</language>
      <itunes:explicit>yes</itunes:explicit>
    <description>A <b>test</b> show</description>
    <link>https://example.test/</link>
    <image><url>https://example.test/art.png</url></image>
    <item>
      <guid isPermaLink="false">episode-1</guid>
      <title>First &amp; Best</title>
      <description><![CDATA[<p>An episode description.</p>]]></description>
      <pubDate>Tue, 01 Jan 2030 00:00:00 GMT</pubDate>
        <itunes:duration>01:02:03</itunes:duration>
        <itunes:season>2</itunes:season>
        <itunes:episode>4</itunes:episode>
        <itunes:explicit>true</itunes:explicit>
      <enclosure url="https://example.test/episode.mp3" type="audio/mpeg" />
    </item>
  </channel>
</rss>
"""


class FeedTests(unittest.TestCase):
    def test_normalize_feed_url(self):
        self.assertEqual(
            normalize_feed_url(" HTTPS://Example.TEST:443/feed.xml#latest "),
            "https://example.test/feed.xml",
        )
        self.assertEqual(
            normalize_feed_url("http://example.test:8080/feed?format=rss"),
            "http://example.test:8080/feed?format=rss",
        )

    def test_normalize_feed_url_rejects_invalid_values(self):
        for value in ("", "example.test/feed.xml", "file:///tmp/feed.xml", "ftp://example.test/feed"):
            with self.assertRaises(ValueError):
                normalize_feed_url(value)

    def test_duration_formats(self):
        self.assertEqual(_duration_to_seconds("01:02:03"), 3723)
        self.assertEqual(_duration_to_seconds("02:03"), 123)
        self.assertEqual(_duration_to_seconds("42"), 42)
        self.assertEqual(_duration_to_seconds("not-a-duration"), 0)

    def test_duration_handles_fractional_and_malformed_values(self):
        self.assertEqual(_duration_to_seconds("0:00:10.6"), 11)
        self.assertEqual(_duration_to_seconds("12:34.4"), 754)
        self.assertEqual(_duration_to_seconds("ab:cd"), 0)
        self.assertEqual(_duration_to_seconds("1:02:03.5"), 3724)
        self.assertEqual(_duration_to_seconds("-5"), 0)
        self.assertEqual(_duration_to_seconds("1:2:3:4"), 0)
        self.assertEqual(_duration_to_seconds(None), 0)

    def test_normalize_feed_url_ipv6_and_empty_host(self):
        self.assertEqual(
            normalize_feed_url("http://[::1]:8080/feed.xml"),
            "http://[::1]:8080/feed.xml",
        )
        for value in ("http://:8080/feed.xml", "http://exa mple.test/feed.xml"):
            with self.assertRaises(ValueError):
                normalize_feed_url(value)

    @unittest.skipUnless(
        importlib.util.find_spec("feedparser"), "feedparser is not installed"
    )
    def test_feed_parser_normalizes_podcast_and_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feed.xml"
            path.write_text(FEED, encoding="utf-8")
            podcast, episodes = fetch_feed(path.as_uri())

        self.assertEqual(podcast["title"], "Example Show")
        self.assertEqual(podcast["description"], "A test show")
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["guid"], "episode-1")
        self.assertEqual(episodes[0]["audio_url"], "https://example.test/episode.mp3")
        self.assertEqual(episodes[0]["duration_seconds"], 3723)
        self.assertGreater(episodes[0]["published"], 0)
        self.assertEqual(podcast["language"], "en-us")
        self.assertTrue(podcast["explicit"])
        self.assertEqual(episodes[0]["season_number"], 2)
        self.assertEqual(episodes[0]["episode_number"], 4)
        self.assertTrue(episodes[0]["explicit"])

    def test_artwork_supports_itunes_image_and_relative_urls(self):
        self.assertEqual(
            _get_artwork({"itunes_image": {"href": "art.jpg"}}, "https://example.test/feed.xml"),
            "https://example.test/art.jpg",
        )

    def test_relative_and_protocol_relative_audio_enclosures_are_resolved(self):
        self.assertEqual(
            resolve_audio_url(
                "https://example.test/feed.xml",
                [{"href": "//cdn.example.test/episode.mp3", "type": "audio/mpeg"}],
            ),
            "https://cdn.example.test/episode.mp3",
        )
        self.assertEqual(
            resolve_audio_url(
                "https://example.test/feed.xml",
                [{"href": "episode.mp3", "type": "audio/mpeg"}],
            ),
            "https://example.test/episode.mp3",
        )
        self.assertEqual(
            resolve_audio_url(
                "https://example.test/feed.xml",
                [
                    {"href": "show-page", "type": "text/html"},
                    {"href": "audio.mp3", "type": "audio/mpeg"},
                ],
            ),
            "https://example.test/audio.mp3",
        )

    def test_audio_fallback_link_must_look_like_audio(self):
        self.assertEqual(
            resolve_audio_url(
                "https://example.test/feed.xml", [], "https://example.test/episode-page"
            ),
            "",
        )
        self.assertEqual(
            resolve_audio_url(
                "https://example.test/feed.xml", [], "https://example.test/episode.mp3"
            ),
            "https://example.test/episode.mp3",
        )
        self.assertEqual(
            resolve_audio_url(
                "https://example.test/feed.xml",
                [{"href": "episode.bin", "type": "application/octet-stream"}],
            ),
            "https://example.test/episode.bin",
        )

    def test_artwork_rejects_non_http_urls(self):
        self.assertEqual(
            _get_artwork({"image": {"href": "file:///tmp/secret.jpg"}}, "https://example.test/"),
            "",
        )
        self.assertEqual(
            _get_artwork({"image": {"href": "https://example.test/art.jpg"}}, "https://example.test/"),
            "https://example.test/art.jpg",
        )

    def test_discover_feed_url_from_homepage_html(self):
        page = """<html><head>
        <link rel="stylesheet" href="/style.css">
        <link rel="alternate" type="application/rss+xml" href="/feed.xml" title="RSS">
        </head><body>Show</body></html>"""
        self.assertEqual(
            discover_feed_url("https://example.test/show", page),
            "https://example.test/feed.xml",
        )
        page_atom = '<link rel="alternate" type="application/atom+xml" href="https://feeds.example.test/atom">'
        self.assertEqual(
            discover_feed_url("https://example.test/", page_atom),
            "https://feeds.example.test/atom",
        )
        self.assertEqual(discover_feed_url("https://example.test/", "<p>no feed here</p>"), "")

    def test_discover_feed_url_skips_invalid_candidates(self):
        page = (
            '<link rel="alternate" type="application/rss+xml" href="file:///etc/passwd">'
            '<link rel="alternate" type="application/rss+xml" href="/ok.xml">'
        )
        self.assertEqual(
            discover_feed_url("https://example.test/show", page),
            "https://example.test/ok.xml",
        )


class _ShowHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        if self.path == "/show":
            body = b'<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>'
            content_type = "text/html"
        elif self.path == "/feed.xml":
            body = FEED.encode()
            content_type = "application/rss+xml"
        else:
            body, content_type = b"missing", "text/plain"
            self.send_response(404)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DiscoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _ShowHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    @unittest.skipUnless(
        importlib.util.find_spec("feedparser"), "feedparser is not installed"
    )
    def test_fetch_feed_or_discover_via_homepage(self):
        podcast, episodes = fetch_feed_or_discover(f"http://127.0.0.1:{self.port}/show")
        self.assertEqual(podcast["title"], "Example Show")
        self.assertEqual(podcast["feed_url"], f"http://127.0.0.1:{self.port}/feed.xml")
        self.assertEqual(len(episodes), 1)



if __name__ == "__main__":
    unittest.main()
