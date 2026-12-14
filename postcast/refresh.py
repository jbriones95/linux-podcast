"""Headless feed refresh used by the systemd user timer.

Runs without a display or GTK so feeds can refresh while the app is closed:
    python3 -m postcast.refresh
"""
import logging
import os
import sys
import time

from .database import Database
from .feed import fetch_feed
from .netfetch import redact_url

logger = logging.getLogger(__name__)


def refresh_all(db, fetch=fetch_feed):
    """Refresh every subscribed podcast. Returns the number of failures."""
    errors = 0
    refreshed = 0
    for podcast in db.podcasts():
        try:
            data, episodes = fetch(podcast.feed_url)
            podcast_id = db.upsert_podcast(data)
            db.sync_episodes(podcast_id, episodes)
            refreshed += 1
        except Exception:
            errors += 1
            logger.warning(
                "Failed to refresh feed %s", redact_url(podcast.feed_url)
            )
    db.set_setting("last_refresh_at", str(int(time.time())))
    print(f"Refreshed {refreshed} podcast(s), {errors} failed.")
    return errors


def main(argv=None):
    level = logging.DEBUG if os.environ.get("POSTCAST_DEBUG") else logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    db = Database()
    try:
        errors = refresh_all(db)
    finally:
        db.close()
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
