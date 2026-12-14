# Postcast

A GTK4 podcast player for [postmarketOS](https://postmarketos.org) and other mobile Linux.

Built with Python + GObject/Gtk, Libadwaita, and GStreamer.

## Screenshots

![Postcast library](screenshots/library.png)

![Podcast detail](screenshots/podcast-detail.png)

## Features

- Subscribe to podcasts by RSS/Atom feed URL, or by podcast homepage URL (feed autodiscovery)
- Search the iTunes podcast directory and subscribe from results
- Stream episodes over the network or download them for offline listening
- Resume playback where you left off, per episode
- Auto-advance to the next unplayed episode
- Episode artwork, descriptions, and durations
- Favorite and mark episodes played or unplayed
- Search and filter episodes in the local library
- Playback speed, skip controls, volume, and sleep timer
- Delete individual downloaded episodes
- Persistent cross-podcast playback queue
- Resumable downloads with retry and storage checks
- Feed refresh on launch and every 30 minutes while the app is running, with new-episode notifications; optional headless refresh timer for when the app is closed (see below)
- OPML subscription backup and restore
- Listening statistics
- MPRIS controls for media keys, headsets, and Phosh
- Mergeable library-state export for moving between devices

## Running locally (desktop)

Requirements: Python 3.9+, GTK4, Libadwaita, GStreamer, PyGObject.

On Alpine / postmarketOS:

```sh
sudo apk add gtk4 libadwaita gstreamer gst-plugins-base gst-plugins-good gst-libav \
     glib-networking ca-certificates py3-gobject3 py3-feedparser
```

Run from source:

```sh
python3 -m postcast
```

Run the test suite:

On Alpine/postmarketOS use the system package (`sudo apk add py3-feedparser`); elsewhere use a virtualenv:

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install feedparser
python3 -m unittest discover -s tests -v
```

## Packaging for postmarketOS

### Install the released apk

Download `postcast-<version>-r0.apk` (and `SHA256SUMS` to verify it) from the
GitHub release, then on the device run:

```sh
apk add --allow-untrusted postcast-<version>-r0.apk
```

Release apks are signed with the pmbootstrap development key unless built by
pmaports builders, hence `--allow-untrusted`.

### Build from pmaports

The canonical `APKBUILD` in this repo builds from the tagged source archive
(`v$pkgver`), so push the release tag first, then:

```sh
mkdir -p testing/postcast   # inside a pmaports checkout (or your fork)
cp APKBUILD testing/postcast/APKBUILD
pmbootstrap checksum postcast   # must be a no-op once the tag is published
pmbootstrap build --arch aarch64 postcast
```

To build unreleased code, archive HEAD and point `source=` at the local file
in your pmaports copy only:

```sh
git archive HEAD -o ../postcast-$pkgver.tar.gz
```

The GitHub release workflow (`.github/workflows/build.yml`) performs the same
steps on a `v*` tag and publishes a **draft** release with the apk and
`SHA256SUMS`; review the draft, smoke-test the apk, then publish it.
Everyday pushes and PRs run the test workflow (`.github/workflows/tests.yml`).

## Background refresh (optional)

The apk ships a headless refresh command and systemd user timer so feeds also
refresh while Postcast is closed:

```sh
postcast-refresh                              # refresh all feeds once
systemctl --user enable --now io.postcast.refresh.timer
```

## Data locations

| What            | Path                                     |
|-----------------|------------------------------------------|
| Database        | `$XDG_DATA_HOME/io.postcast.Postcast/`   |
| Downloads       | `$HOME/Podcasts/` (changeable in Settings) |
| Artwork cache   | `$XDG_CACHE_HOME/io.postcast.Postcast/`  |

## License

GPL-3.0-or-later
