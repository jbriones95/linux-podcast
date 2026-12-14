import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst, GLib

from ..player import Player
from ..chapters import active_chapter
from ..playback_policy import next_after_finish


def _clamped_setting(db, key, default, minimum, maximum):
    try:
        value = float(db.get_setting(key, default))
    except (TypeError, ValueError):
        value = float(default)
    return max(minimum, min(maximum, value))


class Playback:
    """Orchestrates the Player: what is playing, persist positions, auto-advance."""

    def __init__(self, app, player: Player):
        self.app = app
        self.db = app.db
        self.player = player
        self.podcast = None
        self.episode = None
        self._queue = []      # (Podcast, Episode) pairs persisted in the database
        self._queue_index = -1
        self._fallback_queue = []
        self._fallback_index = -1
        self._last_listen_position = 0
        self._error_retry_episode_id = None
        self._error_retry_attempts = 0
        self._retrying_after_error = False
        self._sleep_source = None
        self._sleep_remaining = 0
        self._volume_write_source = None
        self._chapters = []
        self._active_chapter = None
        self._rate = _clamped_setting(self.db, "playback_rate", 1.0, 0.5, 3.0)
        self._volume = _clamped_setting(self.db, "playback_volume", 1.0, 0.0, 1.0)
        self.player.set_volume(self._volume)
        self._load_queue()

        player.connect("position", self._on_position)
        player.connect("seeked", self._on_seeked)
        player.connect("progress", self._on_progress)
        player.connect("state-changed", self._on_state)
        player.connect("finished", self._on_finished)
        player.connect("error", self._on_error)
        player.connect("chapters", self._on_player_chapters)

    # ---------- public ----------
    def set_source(self, podcast, episode, queue=None):
        if podcast is None and episode is not None:
            podcast = self.db.podcast(episode.podcast_id)
        self.podcast = podcast
        self.episode = episode
        self._last_listen_position = episode.position_seconds
        if queue is not None:
            self._fallback_queue = [(podcast, item) for item in queue]
            self._fallback_index = self._index_of(episode.id, self._fallback_queue)
        else:
            self._load_queue()
            self._fallback_queue = [
                (podcast, item) for item in self.db.episodes(podcast.id)
            ]
            self._fallback_index = self._index_of(episode.id, self._fallback_queue)
            self._queue_index = self._index_of(episode.id, self._queue)

    def toggle(self):
        self.player.toggle()

    def seek_to_fraction(self, fraction):
        pos, dur = self.player.position()
        if dur:
            self.player.seek(int(fraction * dur))

    def set_chapters(self, chapters):
        self._chapters = list(chapters or [])
        self._active_chapter = None
        self.app.emit("chapters-changed")

    def chapters(self):
        return tuple(self._chapters)

    def active_chapter(self):
        return self._active_chapter

    def jump_to_chapter(self, chapter):
        if chapter not in self._chapters:
            return False
        return self.player.seek(int(chapter.start_seconds))

    def play(self):
        if not self.episode or not self.episode.playable_uri():
            return False
        return self.player.play()

    def pause(self):
        self.player.pause()
        self._save_position()

    def stop(self):
        self._save_position()
        self.player.stop()

    def add_to_queue(self, podcast, episode):
        if self.db.add_to_queue(episode.id):
            self._load_queue()
            self.app.queue_changed()
            self.app.toast("Added to queue.")
        else:
            self.app.toast("Already in queue.")

    def remove_from_queue(self, episode):
        self.db.remove_from_queue(episode.id)
        self._load_queue()
        self.app.queue_changed()

    def is_queued(self, episode):
        return self.db.is_queued(episode.id)

    def reload_queue(self):
        self._load_queue()

    def _load_queue(self):
        self._queue = self.db.queue_items()
        if self.episode:
            self._queue_index = self._index_of(self.episode.id, self._queue)

    def _save_position(self):
        if self.episode:
            position, _duration = self.player.position()
            if position > 0:
                self.db.set_position(self.episode.id, position)
                self._record_listening(position)

    def _record_listening(self, position):
        delta = int(position) - int(self._last_listen_position)
        if 0 < delta <= 60 and self.episode:
            self.db.record_listening(self.episode.id, delta)
        self._last_listen_position = int(position)

    def skip(self, seconds):
        position, duration = self.player.position()
        target = max(0, position + int(seconds))
        if duration:
            target = min(target, duration)
        self.player.seek(target)

    def set_speed(self, rate):
        self._rate = max(0.5, min(3.0, float(rate)))
        self.db.set_setting("playback_rate", self._rate)
        self.player.set_rate(self._rate)
        self.app.emit("rate-changed", self._rate)

    def speed(self):
        return self._rate

    def set_volume(self, value):
        self._volume = max(0.0, min(1.0, float(value)))
        self.player.set_volume(self._volume)
        self.app.emit("volume-changed", self._volume)
        # Playback follows the slider immediately; persist debounced.
        if self._volume_write_source is not None:
            GLib.source_remove(self._volume_write_source)
        self._volume_write_source = GLib.timeout_add(500, self._flush_volume_setting)

    def _flush_volume_setting(self):
        self._volume_write_source = None
        self.db.set_setting("playback_volume", self._volume)
        return GLib.SOURCE_REMOVE

    def volume(self):
        return self._volume

    def set_sleep_timer(self, minutes):
        self._clear_sleep_timer()
        if minutes:
            self._sleep_remaining = int(minutes) * 60
            self._sleep_source = GLib.timeout_add(1000, self._sleep_tick)
            self.app.emit("sleep-timer-changed", self._sleep_remaining)

    def _clear_sleep_timer(self):
        if self._sleep_source is not None:
            GLib.source_remove(self._sleep_source)
            self._sleep_source = None
        self._sleep_remaining = 0

    def cancel_sleep_timer(self):
        had_timer = bool(self._sleep_source is not None or self._sleep_remaining)
        self._clear_sleep_timer()
        if had_timer:
            self.app.emit("sleep-timer-changed", 0)

    def sleep_remaining(self):
        return self._sleep_remaining

    def _sleep_tick(self):
        if self._sleep_remaining <= 0:
            self._sleep_source = None
            return GLib.SOURCE_REMOVE
        if not self.player.is_playing():
            return True
        self._sleep_remaining -= 1
        if self._sleep_remaining <= 0:
            return self._sleep_expired()
        self.app.emit("sleep-timer-changed", self._sleep_remaining)
        return True

    def _sleep_expired(self):
        self._sleep_source = None
        self._sleep_remaining = 0
        self.pause()
        self.app.toast("Sleep timer ended.")
        self.app.emit("sleep-timer-changed", 0)
        return GLib.SOURCE_REMOVE

    def shutdown(self):
        """Persist the current position before the application exits."""
        self._save_position()
        self.cancel_sleep_timer()
        if self._volume_write_source is not None:
            GLib.source_remove(self._volume_write_source)
            self._flush_volume_setting()
        self.player.close()

    # ---------- queue ----------
    def play_episode(self, podcast, episode, queue=None):
        same_episode = self.episode is not None and self.episode.id == episode.id
        if not same_episode or not self._retrying_after_error:
            self._error_retry_episode_id = None
            self._error_retry_attempts = 0
        self._save_position()
        self.set_source(podcast, episode, queue)
        self.app.emit("now-playing", podcast, episode)
        uri = episode.playable_uri()
        if not uri:
            self.app.toast("This episode has no playable audio URL.")
            return
        self.player.load(uri, episode.position_seconds)
        self.player.set_rate(self._rate)
        self.player.play()

    def play_next(self):
        if not self.episode:
            return False
        nxt = self._next_item()
        if nxt is None:
            self.app.toast("End of list (nothing unplayed left).")
            return False
        self.play_episode(nxt[0], nxt[1])
        return True

    def play_previous(self):
        """Restart the current episode or play the previous queue item."""
        position, _duration = self.player.position()
        if position > 5:
            self.player.seek(0)
            return True
        if self._queue and self._queue_index > 0:
            podcast, episode = self._queue[self._queue_index - 1]
            self._queue_index -= 1
            self.play_episode(podcast, episode)
            return True
        if self._fallback_queue and self._fallback_index > 0:
            podcast, episode = self._fallback_queue[self._fallback_index - 1]
            self._fallback_index -= 1
            self.play_episode(podcast, episode)
            return True
        self.player.seek(0)
        return True

    def smart_rewind(self):
        position, _duration = self.player.position()
        if position > 15:
            self.skip(-15)
            return True
        return self.play_previous()

    def current_episode(self):
        return self.episode

    def can_go_next(self):
        if not self.episode:
            return False
        if self._queue and self._queue_index >= 0:
            return self._queue_index + 1 < len(self._queue)
        return bool(self._fallback_queue and len(self._fallback_queue) > 1)

    def can_go_previous(self):
        return self.episode is not None

    # ---------- internals ----------
    def _index_of(self, episode_id, queue):
        for i, item in enumerate(queue):
            if item[1].id == episode_id:
                return i
        return -1

    def _next_item(self):
        queue = self._queue
        index = self._queue_index
        if queue:
            if index < 0:
                return queue[0]
            if index + 1 < len(queue):
                self._queue_index = index + 1
                return queue[self._queue_index]
            return None

        queue = self._fallback_queue
        if not queue:
            return None
        n = len(queue)
        start = self._fallback_index + 1
        # first unplayed episode after the current one, wrapping around
        for i in range(start, start + n):
            e = queue[i % n][1]
            if e.id != self.episode.id and not e.played:
                self._fallback_index = i % n
                return queue[self._fallback_index]
        # nothing unplayed left: just advance in queue order
        next_index = (self._fallback_index + 1) % n
        nxt = queue[next_index][1]
        if nxt.id == self.episode.id:
            return None
        self._fallback_index = next_index
        return queue[next_index]

    # ---------- callbacks ----------
    def _on_position(self, pos, dur):
        self.app.emit("position", pos, dur)
        chapter = active_chapter(self._chapters, pos)
        if chapter != self._active_chapter:
            self._active_chapter = chapter
            self.app.emit("chapter-changed")

    def _on_seeked(self, position):
        self.app.emit("seeked", position)

    def _on_progress(self, pos, dur):
        if self.episode and pos > 0:
            if pos >= 5:
                self._error_retry_episode_id = None
                self._error_retry_attempts = 0
            delta = int(pos) - int(self._last_listen_position)
            self.db.save_playback_progress(self.episode.id, pos, delta if 0 < delta <= 60 else 0)
            self._last_listen_position = int(pos)

    def _on_state(self, state):
        self.app.emit("playback-state", state)

    def _on_player_chapters(self, chapters):
        self.set_chapters(chapters)

    def _on_finished(self):
        finished = self.episode
        successor = None
        was_queued_last = False
        if finished:
            self._load_queue()
            queue_ids = [episode.id for _podcast, episode in self._queue]
            successor_id = next_after_finish(queue_ids, finished.id)
            if successor_id is not None:
                for item in self._queue:
                    if item[1].id == successor_id:
                        successor = item
                        break
            was_queued_last = (
                bool(queue_ids)
                and finished.id in queue_ids
                and successor_id is None
            )
            if self.db.is_queued(finished.id):
                self.db.remove_from_queue(finished.id)
                self._load_queue()
                self.app.queue_changed()
            self.db.mark_played(finished.id, True, 0)
            self.db.record_listening(finished.id, 0, completed=True)
            self.app.emit("episode-finished", finished.id)
        if successor is not None:
            self.play_episode(successor[0], successor[1])
            return
        if was_queued_last and self._queue:
            # Finished episode was last in a non-empty queue; do not wrap.
            return
        self.play_next()

    def _on_error(self, err):
        if self.episode and self._error_retry_episode_id != self.episode.id:
            self._error_retry_episode_id = self.episode.id
            self._error_retry_attempts = 0
        if self.episode and self._error_retry_attempts < 1:
            self._error_retry_attempts += 1
            self._save_position()
            GLib.idle_add(self._retry_after_error, self.episode.id)
            return
        self.app.emit("playback-error", err)

    def _retry_after_error(self, episode_id):
        if (
            not self.episode
            or self.episode.id != episode_id
            or self.player.desired_state() != Player.STATE_PLAYING
        ):
            return GLib.SOURCE_REMOVE
        self._retrying_after_error = True
        try:
            self.play_episode(self.podcast, self.episode)
        finally:
            self._retrying_after_error = False
        return GLib.SOURCE_REMOVE
