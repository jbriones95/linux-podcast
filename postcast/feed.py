import calendar
import html
import logging
import re
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from .config import USER_AGENT
from .netfetch import fetch_bytes, is_http_url, redact_url

logger = logging.getLogger(__name__)

MAX_FEED_BYTES = 10 * 1024 * 1024
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac"}


class FeedError(Exception):
    pass


def normalize_feed_url(value):
    """Return a canonical HTTP(S) feed URL or raise ValueError."""
    value = (value or "").strip()
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Enter a valid http(s) RSS feed URL.")
    if parts.username or parts.password:
        raise ValueError("RSS feed URLs cannot include credentials.")
    hostname = parts.hostname.lower() if parts.hostname else ""
    if not hostname or any(ord(c) <= 32 or c in " \t\r\n" for c in hostname):
        raise ValueError("Enter a valid http(s) RSS feed URL.")
    # Reject characters that can never be a plain hostname (keep IPv6 colons).
    if ":" not in hostname and not re.fullmatch(r"[a-z0-9.\-]+", hostname):
        raise ValueError("Enter a valid http(s) RSS feed URL.")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("Enter a valid http(s) RSS feed URL.") from exc
    if ":" in hostname:
        host_display = f"[{hostname}]"
    else:
        try:
            host_display = hostname.encode("idna").decode("ascii")
        except (UnicodeError, ValueError) as exc:
            raise ValueError("Enter a valid http(s) RSS feed URL.") from exc
    netloc = host_display
    if port is not None and not ((scheme == "http" and port == 80) or
                                 (scheme == "https" and port == 443)):
        netloc = f"{netloc}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def _duration_to_seconds(value):
    if not value:
        return 0
    parts = str(value).strip().split(":")
    if len(parts) > 3:
        return 0
    try:
        numbers = [float(part) for part in parts]
    except (TypeError, ValueError):
        return 0
    if any(number < 0 for number in numbers):
        return 0
    if len(numbers) == 3:
        total = numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
    elif len(numbers) == 2:
        total = numbers[0] * 60 + numbers[1]
    else:
        total = numbers[0]
    return max(0, int(round(total)))


def _optional_int(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _explicit(value):
    return str(value or "").strip().lower() in {"1", "true", "yes", "explicit"}


def _is_audio_type(media_type):
    media_type = (media_type or "").lower().strip()
    return (
        media_type.startswith("audio/")
        or media_type in ("application/octet-stream", "application/ogg", "application/mp4")
        or not media_type
    )


def resolve_audio_url(base_url, enclosures, fallback_link=""):
    """Choose a valid HTTP(S) audio enclosure and resolve relative URLs.

    The fallback link is only used when it actually looks like an audio file;
    episode web pages are never passed off as audio.
    """
    for enclosure in enclosures or ():
        href = (enclosure.get("href") or "").strip()
        if not href or not _is_audio_type(enclosure.get("type")):
            continue
        candidate = urljoin(base_url, href)
        if is_http_url(candidate):
            return candidate
    fallback = (fallback_link or "").strip()
    if fallback:
        candidate = urljoin(base_url, fallback)
        suffix = Path(urlsplit(candidate).path).suffix.lower()
        if is_http_url(candidate) and suffix in AUDIO_EXTENSIONS:
            return candidate
    return ""


def _clean(text, max_length=20000):
    if not text:
        return ""
    text = str(text)
    text = re.sub(r"(?is)<(script|style)\b.*?>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h[1-6])>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned[:max_length].strip()


def _image_value(value):
    if isinstance(value, dict):
        return value.get("href") or value.get("url") or value.get("href_url") or ""
    return value if isinstance(value, str) else ""


def _get_artwork(entry, base_url=""):
    for value in (
        entry.get("image", {}),
        entry.get("itunes_image", {}),
        entry.get("logo", ""),
    ):
        url = _image_value(value)
        if url:
            candidate = urljoin(base_url, url)
            if is_http_url(candidate):
                return candidate
    links = entry.get("links")
    if links:
        for link in links:
            if link.get("type", "").startswith("image/"):
                candidate = urljoin(base_url, link.get("href", ""))
                if is_http_url(candidate):
                    return candidate
    return ""


def _read_feed_bytes(feed_url):
    """Fetch feed bytes with a timeout and size cap. Returns (bytes, base_url)."""
    if str(feed_url).startswith("file://"):
        # Local files are only used by tests/tools; interactive URLs are http(s).
        path = Path(urllib.request.url2pathname(urlsplit(feed_url).path))
        if path.stat().st_size > MAX_FEED_BYTES:
            raise FeedError("Feed is too large.")
        return path.read_bytes(), feed_url
    try:
        data, final_url = fetch_bytes(
            feed_url, MAX_FEED_BYTES, headers={"User-Agent": USER_AGENT}
        )
    except ValueError as exc:
        raise FeedError(str(exc)) from exc
    except OSError as exc:
        raise FeedError(f"Could not fetch feed: {exc}") from exc
    return data, final_url


def fetch_feed(feed_url):
    """Parse an RSS/Atom feed into (podcast dict, [episode dicts])."""
    import feedparser  # lazy: pure helpers must be importable without it

    data, base_url = _read_feed_bytes(feed_url)
    parsed = feedparser.parse(data)
    if parsed.bozo and not parsed.entries and not getattr(parsed.feed, "title", None):
        exc = getattr(parsed, "bozo_exception", None)
        raise FeedError(f"Could not parse feed: {exc}")

    feed = parsed.feed
    image_url = _get_artwork(feed, base_url)
    podcast = {
        "feed_url": feed_url,
        "title": _clean(feed.get("title", ""), 500) or feed_url,
        "author": _clean(feed.get("author", ""), 500),
        "description": _clean(
            feed.get("subtitle", "")
            or feed.get("summary", "")
            or feed.get("subtitle_detail", {}).get("value", "")
        ),
        "image_url": image_url,
        "link": feed.get("link", ""),
        "language": (feed.get("language", "") or "")[:35],
        "categories": ", ".join(
            str(item.get("term", ""))[:100]
            for item in feed.get("tags", [])[:20] if item.get("term")
        )[:500],
        "explicit": _explicit(feed.get("itunes_explicit")),
    }

    episodes = []
    for entry in parsed.entries:
        audio_url = resolve_audio_url(
            base_url, entry.get("enclosures", []), entry.get("link", "")
        )

        published = None
        if entry.get("published_parsed"):
            published = calendar.timegm(entry.published_parsed)
        elif entry.get("updated_parsed"):
            published = calendar.timegm(entry.updated_parsed)

        guid = (entry.get("id") or audio_url or "")[:4000]
        episodes.append({
            "guid": guid,
            "title": _clean(entry.get("title", ""), 500),
            "description": _clean(
                entry.get("summary", "")
                or entry.get("description", "")
                or (entry.get("content") or [{}])[0].get("value", "")
            ),
            "audio_url": audio_url[:4000],
            "duration_seconds": _duration_to_seconds(entry.get("itunes_duration")),
            "published": published,
            "season_number": _optional_int(entry.get("itunes_season")),
            "episode_number": _optional_int(entry.get("itunes_episode")),
            "explicit": _explicit(
                entry.get("itunes_explicit")
                if entry.get("itunes_explicit") is not None
                else feed.get("itunes_explicit")
            ),
        })
    return podcast, episodes


_FEED_LINK_TYPES = ("rss", "atom", "feed+json", "json+feed")


class _FeedLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        values = dict(attrs)
        rel_tokens = (values.get("rel") or "").lower().split()
        link_type = (values.get("type") or "").lower()
        href = (values.get("href") or "").strip()
        if (
            href
            and "alternate" in rel_tokens
            and any(kind in link_type for kind in _FEED_LINK_TYPES)
        ):
            self.hrefs.append(href)


def discover_feed_url(page_url, html_text):
    """Find a feed URL advertised by a podcast homepage, or return ''."""
    parser = _FeedLinkParser()
    try:
        parser.feed(html_text or "")
    except Exception:
        logger.debug("Could not parse homepage for feed discovery", exc_info=True)
        return ""
    for href in parser.hrefs:
        candidate = urljoin(page_url, href)
        try:
            return normalize_feed_url(candidate)
        except ValueError:
            continue
    return ""


def fetch_feed_or_discover(feed_url):
    """Fetch a feed directly, falling back to homepage autodiscovery.

    The returned podcast's ``feed_url`` always points at the real feed so
    later refreshes do not need discovery again.
    """
    try:
        return fetch_feed(feed_url)
    except FeedError as original:
        if not is_http_url(feed_url):
            raise
        try:
            page, final_url = fetch_bytes(
                feed_url, 2 * 1024 * 1024, timeout=15,
                headers={"User-Agent": USER_AGENT},
            )
        except Exception:
            logger.debug(
                "Feed discovery fetch failed for %s", redact_url(feed_url), exc_info=True
            )
            raise original from None
        discovered = discover_feed_url(final_url, page.decode("utf-8", "replace"))
        if not discovered or discovered == feed_url:
            raise original
        podcast, episodes = fetch_feed(discovered)
        podcast["feed_url"] = discovered
        return podcast, episodes
