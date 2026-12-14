import tempfile
import unittest
from pathlib import Path

from postcast.database import Database
from postcast.interop import export_opml, import_opml


class InteropTests(unittest.TestCase):
    def test_opml_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "library.db")
            db.upsert_podcast(
                {
                    "feed_url": "https://example.test/feed.xml",
                    "title": "Example Show",
                    "link": "https://example.test/",
                }
            )
            path = export_opml(db, Path(tmp) / "subscriptions.opml")
            self.assertEqual(import_opml(path), ["https://example.test/feed.xml"])
            db.close()

    def test_import_opml_filters_invalid_and_duplicate_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "subs.opml"
            path.write_text(
                """<opml version="2.0"><body>
                <outline xmlUrl="https://example.test/feed.xml"/>
                <outline xmlUrl="file:///etc/passwd"/>
                <outline xmlUrl="https://example.test/feed.xml"/>
                </body></opml>""",
                encoding="utf-8",
            )
            self.assertEqual(import_opml(path), ["https://example.test/feed.xml"])



if __name__ == "__main__":
    unittest.main()
