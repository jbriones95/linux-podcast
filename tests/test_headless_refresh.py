import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from postcast.database import Database
from postcast.refresh import main, refresh_all

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Headless Show</title><link>https://example.test/</link>
<item><guid>ep-1</guid><title>Episode One</title>
<enclosure url="https://example.test/ep1.mp3" type="audio/mpeg"/></item>
</channel></rss>
"""


@unittest.skipUnless(
    importlib.util.find_spec("feedparser"), "feedparser is not installed"
)
class HeadlessRefreshTests(unittest.TestCase):
    def _feed_file(self, tmp):
        path = Path(tmp) / "feed.xml"
        path.write_text(FEED, encoding="utf-8")
        return path

    def test_refresh_all_syncs_episodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = self._feed_file(tmp)
            db = Database(Path(tmp) / "library.db")
            db.upsert_podcast({"feed_url": feed.as_uri(), "title": "Headless Show"})
            self.assertEqual(refresh_all(db), 0)
            podcast = db.podcasts()[0]
            self.assertEqual(len(db.episodes(podcast.id)), 1)
            self.assertIsNotNone(db.get_setting("last_refresh_at"))
            db.close()

    def test_refresh_all_continues_after_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = self._feed_file(tmp)
            db = Database(Path(tmp) / "library.db")
            db.upsert_podcast(
                {"feed_url": (Path(tmp) / "missing.xml").as_uri(), "title": "A Bad Show"}
            )
            db.upsert_podcast({"feed_url": feed.as_uri(), "title": "Headless Show"})
            self.assertEqual(refresh_all(db), 1)
            titles = [p.title for p in db.podcasts()]
            self.assertIn("Headless Show", titles)
            good = [p for p in db.podcasts() if p.title == "Headless Show"][0]
            self.assertEqual(len(db.episodes(good.id)), 1)
            db.close()

    def test_main_uses_xdg_data_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            feed = self._feed_file(tmp)
            data_home = Path(tmp) / "data"
            db_path = data_home / "io.postcast.Postcast" / "library.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            db = Database(db_path)
            db.upsert_podcast({"feed_url": feed.as_uri(), "title": "Headless Show"})
            db.close()
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
                self.assertEqual(main([]), 0)
            db = Database(db_path)
            self.assertEqual(len(db.episodes(db.podcasts()[0].id)), 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
