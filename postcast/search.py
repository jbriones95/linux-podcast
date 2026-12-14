import json
import urllib.parse

from .config import USER_AGENT
from .netfetch import fetch_bytes, is_http_url

SEARCH_API = "https://itunes.apple.com/search"
MAX_SEARCH_BYTES = 2 * 1024 * 1024


def search_podcasts(term, limit=25):
    query = urllib.parse.urlencode({
        "media": "podcast",
        "term": term,
        "limit": limit,
    })
    data_bytes, _ = fetch_bytes(
        f"{SEARCH_API}?{query}", MAX_SEARCH_BYTES, timeout=20,
        headers={"User-Agent": USER_AGENT},
    )
    data = json.loads(data_bytes.decode("utf-8"))

    results = []
    for item in data.get("results", []):
        feed_url = item.get("feedUrl")
        if not feed_url or not is_http_url(feed_url):
            continue
        results.append({
            "feed_url": feed_url,
            "title": (item.get("collectionName") or item.get("trackName") or "Unknown")[:500],
            "author": (item.get("artistName", "") or "")[:500],
            "image_url": item.get("artworkUrl600") or item.get("artworkUrl100", ""),
            "track_count": item.get("trackCount", 0),
            "description": (item.get("primaryGenreName", "") or "")[:500],
        })
    return results
