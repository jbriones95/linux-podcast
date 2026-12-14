# Changelog

All notable changes to Postcast are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and releases are tagged `vX.Y.Z` on GitHub.

## [Unreleased]

### Added

- Feed autodiscovery: subscribing with a podcast homepage URL now finds the RSS/Atom feed advertised on the page.
- Headless `postcast-refresh` command plus systemd user timer units (`io.postcast.refresh.timer`) so feeds refresh while the app is closed.
- Refreshed screenshots (library, podcast details, now playing) captured on Linux against the current UI.

## [0.2.6] - 2026-12-14

### Fixed

- Downloads: truncated or spliced files are no longer marked complete; resume is validated with `Content-Range` and `ETag`/`If-Range`, a completed `.part` file finishes via HTTP 416 handling, and non-retryable errors (e.g. HTTP 404) are no longer retried. Downloaded filenames now include the episode ID, so same-titled episodes no longer overwrite each other.
- Feeds: fetching now has a timeout and a 10 MB size cap, so one stalled server can no longer wedge all refreshes. Fractional `itunes:duration` values (`1:02:03.5`) no longer break a whole feed, IPv6 feed URLs are handled, and episode web pages are no longer treated as audio.
- Library database: corrupt or half-migrated databases are quarantined and recreated instead of bricking the app on every launch; migrations are idempotent (schema v7).
- Library sync and OPML imports are validated before merging (allowlisted settings, http(s)-only URLs, size caps, single transaction with rollback), so a crafted sync file can no longer poison settings or the download directory.
- Queue: finishing a mid-queue episode no longer repeats the previous episode.
- Downloads page pagination no longer repeats rows when downloaded files were removed externally; search no longer treats `%`/`_` as wildcards.
- Unsubscribing a podcast now cancels its active downloads and removes its downloaded files; clearing downloads no longer races the downloader.
- Playback: pipeline creation failures and end-of-stream state are handled instead of crashing or getting stuck; chapters from the stream are now wired up.
- Release pipeline: the tagged release now derives its name/version from the tag (asserted against `APKBUILD` and the app version), tests run on every push/PR, the package is staged under `testing/postcast` for pmaports, and the release ships `SHA256SUMS`.

### Added

- GPL-3.0 license text (`LICENSE`) shipped with the source and the package.
- Shared safe HTTP fetching: timeouts, size caps, http(s)-only URLs, and redirect policy (no https→http downgrade, no public→private/loopback jumps) for feeds, artwork, search, and downloads.
- Phone usability: the mini-player seek bar is now a ≥44px touch target and the expanded player opens from a real button; library search and the queue show which podcast each episode belongs to; deleting a downloaded episode asks for confirmation; loading/error states get Retry actions; downloads folder, OPML, and library sync pick files/folders with file dialogs; the "New" tab shows unplayed episodes only.
- Application logging (set `POSTCAST_DEBUG=1` for debug output) with per-feed refresh error reporting.

### Changed

- Version is single-sourced from `postcast/__init__.py`; Python packaging now declares the `feedparser` dependency, builds with `python -m build`, and wheels install the desktop entry, metainfo, and icon.
- Refreshing is documented honestly: feeds refresh on launch and every 30 minutes while the app is running.
