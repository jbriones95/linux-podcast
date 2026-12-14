import logging
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from .config import db_path
from .feed import normalize_feed_url
from .models import Episode, Podcast
from .netfetch import is_http_url
from .performance import timed

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 7

MAX_SYNC_PODCASTS = 1000
MAX_SYNC_EPISODES = 50000
MAX_SYNC_ITEMS = 50000


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bounded_int(value, default=0, minimum=None, maximum=None):
    result = _safe_int(value, default)
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def _bounded_text(value, limit):
    return str(value or "")[:limit]

SCHEMA = """
CREATE TABLE IF NOT EXISTS podcasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_url TEXT UNIQUE NOT NULL,
    title TEXT DEFAULT '',
    author TEXT DEFAULT '',
    description TEXT DEFAULT '',
    image_url TEXT DEFAULT '',
    link TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    guid TEXT DEFAULT '',
    title TEXT DEFAULT '',
    description TEXT DEFAULT '',
    audio_url TEXT DEFAULT '',
    duration_seconds INTEGER DEFAULT 0,
    published INTEGER,
    downloaded_path TEXT DEFAULT '',
    played INTEGER DEFAULT 0,
    favorite INTEGER DEFAULT 0,
    position_seconds INTEGER DEFAULT 0,
    UNIQUE(podcast_id, guid)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_episodes_podcast ON episodes(podcast_id);
CREATE INDEX IF NOT EXISTS idx_episodes_published ON episodes(published);
"""


class Database:
    def __init__(self, path=None):
        self.path = str(path or db_path())
        self._lock = threading.RLock()
        self.conn = None
        self.recovered_from_corruption = None
        try:
            self._open()
        except sqlite3.DatabaseError:
            logger.exception("Library database is corrupt; recreating it at %s", self.path)
            self._quarantine_corrupt()
            self._open()

    def _open(self):
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _quarantine_corrupt(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except sqlite3.DatabaseError:
                pass
            self.conn = None
        if self.path == ":memory:":
            return
        stamp = int(time.time())
        base = Path(self.path)
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(str(base) + suffix)
            if candidate.exists():
                candidate.replace(Path(f"{candidate}.corrupt-{stamp}"))
        self.recovered_from_corruption = str(base)

    def _add_column(self, table, name, definition):
        columns = {
            row[1] for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if name not in columns:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def _migrate(self):
        """Create or upgrade the database without dropping user data."""
        current = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema {current} is newer than supported version "
                f"{SCHEMA_VERSION}"
            )

        if current < 1:
            # CREATE IF NOT EXISTS makes this safe for databases created before
            # schema versioning was introduced.
            self.conn.executescript(SCHEMA)
            current = 1

        if current < 2:
            self._add_column("episodes", "favorite", "INTEGER DEFAULT 0")
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_favorite ON episodes(favorite)"
            )
            self.conn.commit()
            current = 2

        if current < 3:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id INTEGER NOT NULL UNIQUE REFERENCES episodes(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    added_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_queue_position ON queue(position, id);
                """
            )
            current = 3

        if current < 4:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS listening_stats (
                    episode_id INTEGER PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
                    seconds INTEGER NOT NULL DEFAULT 0,
                    completed INTEGER NOT NULL DEFAULT 0,
                    last_played INTEGER NOT NULL
                );
                """
            )
            current = 4

        if current < 5:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS download_jobs (
                    episode_id INTEGER PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
                    url TEXT NOT NULL,
                    destination_path TEXT NOT NULL,
                    partial_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    bytes_downloaded INTEGER NOT NULL DEFAULT 0,
                    total_bytes INTEGER,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    error_kind TEXT,
                    error_message TEXT,
                    position INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_download_jobs_status_position
                    ON download_jobs(status, position, created_at);
                """
            )
            current = 5

        if current < 6:
            self._add_column("podcasts", "language", "TEXT DEFAULT ''")
            self._add_column("podcasts", "categories", "TEXT DEFAULT ''")
            self._add_column("podcasts", "explicit", "INTEGER DEFAULT 0")
            self._add_column("episodes", "season_number", "INTEGER")
            self._add_column("episodes", "episode_number", "INTEGER")
            self._add_column("episodes", "explicit", "INTEGER DEFAULT 0")
            self.conn.commit()
            current = 6

        if current < 7:
            self._add_column("download_jobs", "etag", "TEXT")
            self._add_column("download_jobs", "last_modified", "TEXT")
            self.conn.commit()
            current = 7

        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.conn.commit()

    def close(self):
        with self._lock:
            if self.conn is not None:
                self.conn.close()
                self.conn = None

    # ---- podcasts ----
    def upsert_podcast(self, data: dict) -> int:
        with self._lock:
            podcast_id = self._upsert_podcast_locked(data)
            self.conn.commit()
            return podcast_id

    def _upsert_podcast_locked(self, data: dict) -> int:
        values = {
            "feed_url": data["feed_url"],
            "title": data.get("title", ""),
            "author": data.get("author", ""),
            "description": data.get("description", ""),
            "image_url": data.get("image_url", ""),
            "link": data.get("link", ""),
            "language": data.get("language", ""),
            "categories": data.get("categories", ""),
            "explicit": 1 if data.get("explicit") else 0,
        }
        self.conn.execute(
            """INSERT INTO podcasts
               (feed_url, title, author, description, image_url, link, language, categories, explicit)
               VALUES (:feed_url, :title, :author, :description, :image_url, :link,
                       :language, :categories, :explicit)
               ON CONFLICT(feed_url) DO UPDATE SET
                 title=excluded.title, author=excluded.author,
                 description=excluded.description,
                 image_url=CASE WHEN excluded.image_url != ''
                                THEN excluded.image_url ELSE podcasts.image_url END,
                  link=excluded.link, language=excluded.language,
                  categories=excluded.categories, explicit=excluded.explicit""",
            values,
        )
        row = self.conn.execute(
            "SELECT id FROM podcasts WHERE feed_url = ?", (values["feed_url"],)
        ).fetchone()
        return row["id"]

    @timed("db.podcasts")
    def podcasts(self):
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM podcasts ORDER BY title COLLATE NOCASE"
            ).fetchall()
            pod = [Podcast.from_row(r) for r in rows]
            # episode counts
            counts = dict(
                self.conn.execute(
                    "SELECT podcast_id, COUNT(*) FROM episodes GROUP BY podcast_id"
                ).fetchall()
            )
            for p in pod:
                p.episode_count = counts.get(p.id, 0)
            return pod

    @timed("db.podcast")
    def podcast(self, podcast_id) -> Podcast:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM podcasts WHERE id = ?", (podcast_id,)
            ).fetchone()
            return Podcast.from_row(row)

    def delete_podcast(self, podcast_id):
        with self._lock:
            self.conn.execute("DELETE FROM episodes WHERE podcast_id = ?", (podcast_id,))
            self.conn.execute("DELETE FROM podcasts WHERE id = ?", (podcast_id,))
            self.conn.commit()

    def podcast_download_paths(self, podcast_id):
        """Downloaded/partial file paths for a podcast (collect before deleting it)."""
        with self._lock:
            paths = [
                row[0]
                for row in self.conn.execute(
                    "SELECT downloaded_path FROM episodes "
                    "WHERE podcast_id = ? AND downloaded_path != ''",
                    (podcast_id,),
                ).fetchall()
            ]
            paths.extend(
                row[0]
                for row in self.conn.execute(
                    """SELECT j.partial_path FROM download_jobs j
                       JOIN episodes e ON e.id = j.episode_id WHERE e.podcast_id = ?""",
                    (podcast_id,),
                ).fetchall()
            )
            return paths

    def episodes_with_downloads(self):
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM episodes WHERE downloaded_path != ''"
            ).fetchall()
            return [Episode.from_row(row) for row in rows]

    # ---- episodes ----
    @timed("db.episodes")
    def episodes(self, podcast_id, limit=None, offset=0):
        with self._lock:
            query = """SELECT * FROM episodes WHERE podcast_id = ?
                       ORDER BY COALESCE(published, 0) DESC, id DESC"""
            params = [podcast_id]
            if limit is not None:
                query += " LIMIT ? OFFSET ?"
                params.extend([int(limit), int(offset)])
            rows = self.conn.execute(query, params).fetchall()
            return [Episode.from_row(r) for r in rows]

    @timed("db.search_episodes")
    def search_episodes(
        self,
        query="",
        favorites_only=False,
        unplayed_only=False,
        downloaded_only=False,
        limit=None,
        offset=0,
    ):
        """Search local episode and podcast metadata with optional filters."""
        with self._lock:
            clauses = []
            params = []
            if query.strip():
                escaped = (
                    query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                )
                term = f"%{escaped}%"
                clauses.append(
                    "(e.title LIKE ? ESCAPE '\\' COLLATE NOCASE OR e.description LIKE ? ESCAPE '\\' COLLATE NOCASE "
                    "OR p.title LIKE ? ESCAPE '\\' COLLATE NOCASE OR p.author LIKE ? ESCAPE '\\' COLLATE NOCASE)"
                )
                params.extend([term, term, term, term])
            if favorites_only:
                clauses.append("e.favorite = 1")
            if unplayed_only:
                clauses.append("e.played = 0")
            if downloaded_only:
                clauses.append("e.downloaded_path != ''")

            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            sql = f"""SELECT e.*, p.id AS result_podcast_id,
                           p.feed_url AS result_feed_url, p.title AS result_podcast_title,
                           p.author AS result_podcast_author, p.description AS result_podcast_description,
                           p.image_url AS result_podcast_image_url, p.link AS result_podcast_link
                     FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
                     {where}
                     ORDER BY COALESCE(e.published, 0) DESC, e.id DESC"""
            # Downloaded files are verified on disk in Python, so paginate
            # after filtering instead of LIMIT-then-filter (which repeats rows).
            if limit is not None and not downloaded_only:
                sql += " LIMIT ? OFFSET ?"
                params.extend([int(limit), int(offset)])
            rows = self.conn.execute(sql, params).fetchall()
            results = []
            for row in rows:
                episode = Episode.from_row(row)
                if downloaded_only and not episode.is_downloaded:
                    continue
                podcast = Podcast(
                    id=row["result_podcast_id"],
                    feed_url=row["result_feed_url"],
                    title=row["result_podcast_title"] or "",
                    author=row["result_podcast_author"] or "",
                    description=row["result_podcast_description"] or "",
                    image_url=row["result_podcast_image_url"] or "",
                    link=row["result_podcast_link"] or "",
                )
                results.append((episode, podcast))
            if downloaded_only and limit is not None:
                return results[int(offset):int(offset) + int(limit)]
            return results

    @timed("db.recent_episodes")
    def recent_episodes(self, limit=None, offset=0, unplayed_only=False):
        """Return newest episodes across all subscribed podcasts."""
        with self._lock:
            query = """SELECT e.*, p.id AS result_podcast_id,
                              p.feed_url AS result_feed_url, p.title AS result_podcast_title,
                              p.author AS result_podcast_author, p.description AS result_podcast_description,
                              p.image_url AS result_podcast_image_url, p.link AS result_podcast_link
                       FROM episodes e JOIN podcasts p ON p.id=e.podcast_id"""
            if unplayed_only:
                query += " WHERE e.played = 0"
            query += " ORDER BY COALESCE(e.published, 0) DESC, e.id DESC"
            params = ()
            if limit is not None:
                query += " LIMIT ? OFFSET ?"
                params = (int(limit), int(offset))
            rows = self.conn.execute(query, params).fetchall()
            return self._episode_podcast_results(rows)

    @staticmethod
    def _episode_podcast_results(rows):
        results = []
        for row in rows:
            results.append(
                (
                    Episode.from_row(row),
                    Podcast(
                        id=row["result_podcast_id"],
                        feed_url=row["result_feed_url"],
                        title=row["result_podcast_title"] or "",
                        author=row["result_podcast_author"] or "",
                        description=row["result_podcast_description"] or "",
                        image_url=row["result_podcast_image_url"] or "",
                        link=row["result_podcast_link"] or "",
                    ),
                )
            )
        return results

    @timed("db.episode")
    def episode(self, episode_id) -> Episode:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM episodes WHERE id = ?", (episode_id,)
            ).fetchone()
            return Episode.from_row(row)

    def episode_by_audio_url(self, audio_url):
        with self._lock:
            row = self.conn.execute(
                """SELECT e.*, p.id AS result_podcast_id,
                          p.feed_url AS result_feed_url, p.title AS result_podcast_title,
                          p.author AS result_podcast_author, p.description AS result_podcast_description,
                          p.image_url AS result_podcast_image_url, p.link AS result_podcast_link
                   FROM episodes e JOIN podcasts p ON p.id=e.podcast_id
                   WHERE e.audio_url=?""",
                (audio_url,),
            ).fetchone()
            if row is None:
                return None
            episode = Episode.from_row(row)
            podcast = Podcast(
                id=row["result_podcast_id"],
                feed_url=row["result_feed_url"],
                title=row["result_podcast_title"] or "",
                author=row["result_podcast_author"] or "",
                description=row["result_podcast_description"] or "",
                image_url=row["result_podcast_image_url"] or "",
                link=row["result_podcast_link"] or "",
            )
            return episode, podcast

    def episode_by_playable_uri(self, uri):
        with self._lock:
            local_path = unquote(urlparse(uri).path) if uri.startswith("file://") else uri
            row = self.conn.execute(
                """SELECT e.*, p.id AS result_podcast_id,
                           p.feed_url AS result_feed_url, p.title AS result_podcast_title,
                           p.author AS result_podcast_author, p.description AS result_podcast_description,
                           p.image_url AS result_podcast_image_url, p.link AS result_podcast_link
                    FROM episodes e JOIN podcasts p ON p.id=e.podcast_id
                    WHERE e.audio_url=? OR e.downloaded_path=? OR e.downloaded_path=?""",
                (uri, uri, local_path),
            ).fetchone()
            if row is None:
                return None
            return Episode.from_row(row), Podcast(
                id=row["result_podcast_id"],
                feed_url=row["result_feed_url"],
                title=row["result_podcast_title"] or "",
                author=row["result_podcast_author"] or "",
                description=row["result_podcast_description"] or "",
                image_url=row["result_podcast_image_url"] or "",
                link=row["result_podcast_link"] or "",
            )

    def sync_episodes(self, podcast_id, episodes):
        with self._lock:
            new_count = 0
            try:
                for ep in episodes:
                    if not ep.get("audio_url"):
                        continue
                    guid = _bounded_text(ep.get("guid") or ep["audio_url"], 4000)
                    exists = self.conn.execute(
                        "SELECT 1 FROM episodes WHERE podcast_id=? AND guid=?",
                        (podcast_id, guid),
                    ).fetchone()
                    if exists is None:
                        new_count += 1
                    published = ep.get("published")
                    self.conn.execute(
                        """INSERT INTO episodes
                           (podcast_id, guid, title, description, audio_url,
                            duration_seconds, published, season_number, episode_number, explicit)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(podcast_id, guid) DO UPDATE SET
                             title=excluded.title, description=excluded.description,
                             audio_url=excluded.audio_url,
                              duration_seconds=excluded.duration_seconds,
                              published=excluded.published,
                              season_number=excluded.season_number,
                              episode_number=excluded.episode_number,
                              explicit=excluded.explicit""",
                        (
                            podcast_id,
                            guid,
                            _bounded_text(ep.get("title", ""), 500),
                            _bounded_text(ep.get("description", ""), 20000),
                            _bounded_text(ep["audio_url"], 4000),
                            _bounded_int(ep.get("duration_seconds"), 0, minimum=0),
                            _safe_int(published, None) if published is not None else None,
                            _safe_int(ep.get("season_number"), None) if ep.get("season_number") is not None else None,
                            _safe_int(ep.get("episode_number"), None) if ep.get("episode_number") is not None else None,
                            1 if ep.get("explicit") else 0,
                        ),
                    )
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            return new_count

    def mark_played(self, episode_id, played=True, position_seconds=0):
        with self._lock:
            self.conn.execute(
                "UPDATE episodes SET played=?, position_seconds=? WHERE id=?",
                (1 if played else 0, position_seconds, episode_id),
            )
            self.conn.commit()

    def set_favorite(self, episode_id, favorite=True):
        with self._lock:
            self.conn.execute(
                "UPDATE episodes SET favorite=? WHERE id=?",
                (1 if favorite else 0, episode_id),
            )
            self.conn.commit()

    # ---- playback queue ----
    @timed("db.queue_items")
    def queue_items(self):
        with self._lock:
            rows = self.conn.execute(
                """SELECT e.*, p.id AS result_podcast_id,
                           p.feed_url AS result_feed_url, p.title AS result_podcast_title,
                           p.author AS result_podcast_author, p.description AS result_podcast_description,
                           p.image_url AS result_podcast_image_url, p.link AS result_podcast_link
                    FROM queue q
                    JOIN episodes e ON e.id = q.episode_id
                    JOIN podcasts p ON p.id = e.podcast_id
                    ORDER BY q.position, q.id"""
            ).fetchall()
            results = []
            for row in rows:
                results.append(
                    (
                        Episode.from_row(row),
                        Podcast(
                            id=row["result_podcast_id"],
                            feed_url=row["result_feed_url"],
                            title=row["result_podcast_title"] or "",
                            author=row["result_podcast_author"] or "",
                            description=row["result_podcast_description"] or "",
                            image_url=row["result_podcast_image_url"] or "",
                            link=row["result_podcast_link"] or "",
                        ),
                    )
                )
            return results

    def is_queued(self, episode_id):
        with self._lock:
            return self.conn.execute(
                "SELECT 1 FROM queue WHERE episode_id=?", (episode_id,)
            ).fetchone() is not None

    def add_to_queue(self, episode_id):
        with self._lock:
            if self.is_queued(episode_id):
                return False
            position = self.conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM queue"
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO queue(episode_id, position, added_at) VALUES (?, ?, ?)",
                (episode_id, position, int(time.time())),
            )
            self.conn.commit()
            return True

    def remove_from_queue(self, episode_id):
        with self._lock:
            self.conn.execute("DELETE FROM queue WHERE episode_id=?", (episode_id,))
            self.conn.commit()

    def move_queue_item(self, episode_id, target_position):
        with self._lock:
            rows = self.conn.execute(
                "SELECT episode_id FROM queue ORDER BY position, id"
            ).fetchall()
            ids = [row[0] for row in rows]
            if episode_id not in ids or not ids:
                return False
            ids.remove(episode_id)
            target_position = max(0, min(int(target_position), len(ids)))
            ids.insert(target_position, episode_id)
            self.conn.executemany(
                "UPDATE queue SET position=? WHERE episode_id=?",
                [(position, item_id) for position, item_id in enumerate(ids)],
            )
            self.conn.commit()
            return True

    def clear_queue(self):
        with self._lock:
            self.conn.execute("DELETE FROM queue")
            self.conn.commit()

    # ---- statistics ----
    def record_listening(self, episode_id, seconds, completed=False):
        seconds = max(0, int(seconds))
        if seconds == 0 and not completed:
            return
        with self._lock:
            self.conn.execute(
                """INSERT INTO listening_stats(episode_id, seconds, completed, last_played)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(episode_id) DO UPDATE SET
                     seconds=listening_stats.seconds + excluded.seconds,
                     completed=listening_stats.completed + excluded.completed,
                     last_played=excluded.last_played""",
                (episode_id, seconds, 1 if completed else 0, int(time.time())),
            )
            self.conn.commit()

    def listening_summary(self):
        with self._lock:
            return self.conn.execute(
                """SELECT p.id, p.title, SUM(s.seconds) AS seconds,
                          SUM(s.completed) AS completed
                   FROM listening_stats s
                   JOIN episodes e ON e.id=s.episode_id
                   JOIN podcasts p ON p.id=e.podcast_id
                   GROUP BY p.id, p.title
                   ORDER BY seconds DESC"""
            ).fetchall()

    # ---- portable sync state ----
    def export_sync_state(self):
        """Return mergeable library state without machine-specific file paths."""
        with self._lock:
            podcasts = [dict(row) for row in self.conn.execute("SELECT * FROM podcasts")]
            episodes = []
            for row in self.conn.execute(
                """SELECT e.*, p.feed_url FROM episodes e
                   JOIN podcasts p ON p.id=e.podcast_id"""
            ):
                item = dict(row)
                item.pop("id", None)
                item.pop("podcast_id", None)
                item.pop("downloaded_path", None)
                episodes.append(item)
            queue = [
                dict(row)
                for row in self.conn.execute(
                    """SELECT p.feed_url, e.guid, q.position
                       FROM queue q JOIN episodes e ON e.id=q.episode_id
                       JOIN podcasts p ON p.id=e.podcast_id
                       ORDER BY q.position, q.id"""
                )
            ]
            listening = []
            for row in self.conn.execute(
                """SELECT p.feed_url, e.guid, s.seconds, s.completed, s.last_played
                   FROM listening_stats s JOIN episodes e ON e.id=s.episode_id
                   JOIN podcasts p ON p.id=e.podcast_id"""
            ):
                listening.append(dict(row))
            settings = {
                key: self.get_setting(key)
                for key in ("playback_rate", "playback_volume")
                if self.get_setting(key) is not None
            }
            return {
                "version": 1,
                "podcasts": podcasts,
                "episodes": episodes,
                "queue": queue,
                "listening": listening,
                "settings": settings,
            }

    def import_sync_state(self, state):
        """Merge portable state, retaining local downloaded file paths.

        The whole payload is validated before anything is written: only
        allowlisted settings (clamped), normalized feed URLs, http(s) audio
        and image URLs, bounded counts/text, and a single transaction.
        """
        if not isinstance(state, dict):
            raise ValueError("Invalid library sync file.")
        if state.get("version") != 1:
            raise ValueError("Unsupported library sync version.")

        def _list(name):
            value = state.get(name, [])
            if not isinstance(value, list):
                raise ValueError(f"Invalid library sync file: {name} must be a list.")
            return value

        podcasts_in = _list("podcasts")
        episodes_in = _list("episodes")
        queue_in = _list("queue")
        listening_in = _list("listening")
        if (
            len(podcasts_in) > MAX_SYNC_PODCASTS
            or len(episodes_in) > MAX_SYNC_EPISODES
            or len(queue_in) > MAX_SYNC_ITEMS
            or len(listening_in) > MAX_SYNC_ITEMS
        ):
            raise ValueError("Library sync file is too large.")

        podcasts = []
        for item in podcasts_in:
            if not isinstance(item, dict):
                continue
            try:
                feed_url = normalize_feed_url(item.get("feed_url", ""))
            except (ValueError, TypeError):
                logger.warning("Skipping sync podcast with invalid feed URL")
                continue
            podcasts.append({
                "feed_url": feed_url,
                "title": _bounded_text(item.get("title"), 500),
                "author": _bounded_text(item.get("author"), 500),
                "description": _bounded_text(item.get("description"), 20000),
                "image_url": _bounded_text(item.get("image_url"), 4000) if is_http_url(item.get("image_url")) else "",
                "link": _bounded_text(item.get("link"), 4000) if is_http_url(item.get("link")) else "",
                "language": _bounded_text(item.get("language"), 35),
                "categories": _bounded_text(item.get("categories"), 500),
                "explicit": bool(item.get("explicit")),
            })
        known_feeds = {podcast["feed_url"] for podcast in podcasts}

        episodes = []
        for item in episodes_in:
            if not isinstance(item, dict):
                continue
            try:
                feed_url = normalize_feed_url(item.get("feed_url", ""))
            except (ValueError, TypeError):
                continue
            if feed_url not in known_feeds or not is_http_url(item.get("audio_url")):
                continue
            published = item.get("published")
            episodes.append({
                "feed_url": feed_url,
                "guid": _bounded_text(item.get("guid") or item.get("audio_url"), 4000),
                "title": _bounded_text(item.get("title"), 500),
                "description": _bounded_text(item.get("description"), 20000),
                "audio_url": _bounded_text(item.get("audio_url"), 4000),
                "duration_seconds": _bounded_int(item.get("duration_seconds"), 0, minimum=0),
                "published": _safe_int(published, None) if published is not None else None,
                "season_number": _safe_int(item.get("season_number"), None) if item.get("season_number") is not None else None,
                "episode_number": _safe_int(item.get("episode_number"), None) if item.get("episode_number") is not None else None,
                "explicit": bool(item.get("explicit")),
                "played": 1 if item.get("played") else 0,
                "favorite": 1 if item.get("favorite") else 0,
                "position_seconds": _bounded_int(item.get("position_seconds"), 0, minimum=0),
            })

        def _keyed(items):
            result = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    feed_url = normalize_feed_url(item.get("feed_url", ""))
                except (ValueError, TypeError):
                    continue
                result.append({
                    "feed_url": feed_url,
                    "guid": _bounded_text(item.get("guid"), 4000),
                    "position": _bounded_int(item.get("position"), 0, minimum=0),
                    "seconds": _bounded_int(item.get("seconds"), 0, minimum=0),
                    "completed": 1 if item.get("completed") else 0,
                    "last_played": _bounded_int(item.get("last_played"), 0, minimum=0),
                })
            return result

        settings = {}
        raw_settings = state.get("settings", {})
        if isinstance(raw_settings, dict):
            for key, bounds in (("playback_rate", (0.5, 3.0)), ("playback_volume", (0.0, 1.0))):
                try:
                    value = float(raw_settings[key])
                except (KeyError, TypeError, ValueError):
                    continue
                settings[key] = str(min(bounds[1], max(bounds[0], value)))

        with self._lock:
            try:
                podcast_ids = {}
                for podcast in podcasts:
                    podcast_ids[podcast["feed_url"]] = self._upsert_podcast_locked(podcast)

                episode_ids = {}
                for episode in episodes:
                    podcast_id = podcast_ids[episode["feed_url"]]
                    guid = episode["guid"]
                    existing = self.conn.execute(
                        "SELECT id FROM episodes WHERE podcast_id=? AND guid=?",
                        (podcast_id, guid),
                    ).fetchone()
                    if existing is None:
                        self.conn.execute(
                            """INSERT INTO episodes
                               (podcast_id, guid, title, description, audio_url,
                                duration_seconds, published, played, favorite, position_seconds,
                                season_number, episode_number, explicit)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                podcast_id, guid, episode["title"], episode["description"],
                                episode["audio_url"], episode["duration_seconds"],
                                episode["published"], episode["played"], episode["favorite"],
                                episode["position_seconds"], episode["season_number"],
                                episode["episode_number"], 1 if episode["explicit"] else 0,
                            ),
                        )
                    else:
                        self.conn.execute(
                            """UPDATE episodes SET
                               played=MAX(played, ?), favorite=MAX(favorite, ?),
                               position_seconds=MAX(position_seconds, ?)
                               WHERE id=?""",
                            (episode["played"], episode["favorite"],
                             episode["position_seconds"], existing["id"]),
                        )
                    row = self.conn.execute(
                        "SELECT id FROM episodes WHERE podcast_id=? AND guid=?",
                        (podcast_id, guid),
                    ).fetchone()
                    episode_ids[(episode["feed_url"], guid)] = row["id"]

                for item in _keyed(queue_in):
                    episode_id = episode_ids.get((item["feed_url"], item["guid"]))
                    if episode_id is not None:
                        self.conn.execute(
                            "INSERT OR IGNORE INTO queue(episode_id, position, added_at) VALUES (?, ?, ?)",
                            (episode_id, item["position"], int(time.time())),
                        )

                for item in _keyed(listening_in):
                    episode_id = episode_ids.get((item["feed_url"], item["guid"]))
                    if episode_id is not None:
                        self.conn.execute(
                            """INSERT INTO listening_stats(episode_id, seconds, completed, last_played)
                               VALUES (?, ?, ?, ?)
                               ON CONFLICT(episode_id) DO UPDATE SET
                                 seconds=MAX(listening_stats.seconds, excluded.seconds),
                                 completed=MAX(listening_stats.completed, excluded.completed),
                                 last_played=MAX(listening_stats.last_played, excluded.last_played)""",
                            (episode_id, item["seconds"], item["completed"], item["last_played"]),
                        )
                for key, value in settings.items():
                    self._set_setting_locked(key, value)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            return len(episode_ids)

    def set_position(self, episode_id, position_seconds):
        with self._lock:
            self.conn.execute(
                "UPDATE episodes SET position_seconds=? WHERE id=?", (position_seconds, episode_id)
            )
            self.conn.commit()

    def save_playback_progress(self, episode_id, position_seconds, listened_seconds):
        """Persist position and listening progress in one transaction."""
        listened_seconds = max(0, int(listened_seconds))
        with self._lock:
            self.conn.execute(
                "UPDATE episodes SET position_seconds=? WHERE id=?",
                (int(position_seconds), episode_id),
            )
            if listened_seconds:
                self.conn.execute(
                    """INSERT INTO listening_stats(episode_id, seconds, completed, last_played)
                       VALUES (?, ?, 0, ?)
                       ON CONFLICT(episode_id) DO UPDATE SET
                         seconds=listening_stats.seconds + excluded.seconds,
                         last_played=excluded.last_played""",
                    (episode_id, listened_seconds, int(time.time())),
                )
            self.conn.commit()

    def set_downloaded(self, episode_id, path):
        with self._lock:
            self.conn.execute(
                "UPDATE episodes SET downloaded_path=? WHERE id=?", (str(path), episode_id)
            )
            self.conn.commit()

    def clear_download(self, episode_id):
        with self._lock:
            self.conn.execute("UPDATE episodes SET downloaded_path='' WHERE id=?", (episode_id,))
            self.conn.commit()

    # ---- durable downloads ----
    def enqueue_download(self, episode_id, url, destination_path, partial_path):
        now = int(time.time())
        with self._lock:
            existing = self.conn.execute(
                "SELECT status FROM download_jobs WHERE episode_id = ?", (episode_id,)
            ).fetchone()
            if existing is not None:
                if existing["status"] != "failed":
                    return False
                self.conn.execute(
                    """UPDATE download_jobs SET url=?, destination_path=?, partial_path=?,
                       status='queued', bytes_downloaded=0, total_bytes=NULL,
                       etag=NULL, last_modified=NULL,
                       error_kind=NULL, error_message=NULL, updated_at=?
                       WHERE episode_id=?""",
                    (url, str(destination_path), str(partial_path), now, episode_id),
                )
                self.conn.commit()
                return True
            position = self.conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM download_jobs"
            ).fetchone()[0]
            self.conn.execute(
                """INSERT INTO download_jobs
                   (episode_id, url, destination_path, partial_path, status,
                    position, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)""",
                (episode_id, url, str(destination_path), str(partial_path), position, now, now),
            )
            self.conn.commit()
            return True

    def download_job(self, episode_id):
        jobs = self.download_jobs(episode_id=episode_id)
        return jobs[0] if jobs else None

    def download_jobs(self, statuses=None, episode_id=None):
        with self._lock:
            clauses = []
            params = []
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                clauses.append(f"j.status IN ({placeholders})")
                params.extend(statuses)
            if episode_id is not None:
                clauses.append("j.episode_id = ?")
                params.append(episode_id)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self.conn.execute(
                f"""SELECT j.*, e.title, e.audio_url, p.title AS podcast_title
                    FROM download_jobs j
                    JOIN episodes e ON e.id = j.episode_id
                    JOIN podcasts p ON p.id = e.podcast_id
                    {where}
                    ORDER BY j.position, j.created_at""",
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def update_download_job(self, episode_id, **fields):
        allowed = {
            "status", "bytes_downloaded", "total_bytes", "attempts",
            "error_kind", "error_message", "position", "url",
            "destination_path", "partial_path", "etag", "last_modified",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return False
        updates["updated_at"] = int(time.time())
        with self._lock:
            if self.conn is None:
                logger.debug("Ignoring download job update after database close")
                return False
            assignments = ", ".join(f"{key} = ?" for key in updates)
            values = list(updates.values()) + [episode_id]
            cursor = self.conn.execute(
                f"UPDATE download_jobs SET {assignments} WHERE episode_id = ?", values
            )
            self.conn.commit()
            return cursor.rowcount == 1

    def reconcile_download_jobs(self):
        with self._lock:
            self.conn.execute(
                "UPDATE download_jobs SET status='queued', updated_at=? WHERE status='downloading'",
                (int(time.time()),),
            )
            self.conn.execute(
                "DELETE FROM download_jobs WHERE episode_id NOT IN (SELECT id FROM episodes)"
            )
            self.conn.commit()

    def remove_download_job(self, episode_id):
        with self._lock:
            self.conn.execute("DELETE FROM download_jobs WHERE episode_id=?", (episode_id,))
            self.conn.commit()

    # ---- settings ----
    def get_setting(self, key, default=None):
        with self._lock:
            if self.conn is None:
                return default
            row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key, value):
        with self._lock:
            self._set_setting_locked(key, value)
            self.conn.commit()

    def _set_setting_locked(self, key, value):
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
