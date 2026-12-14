import logging
import xml.etree.ElementTree as ET
from pathlib import Path

from .feed import normalize_feed_url

logger = logging.getLogger(__name__)

MAX_OPML_BYTES = 5 * 1024 * 1024
MAX_OPML_OUTLINES = 5000


def export_opml(db, path):
    """Write subscribed feeds in the standard OPML 2.0 format."""
    root = ET.Element("opml", version="2.0")
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = "Postcast subscriptions"
    body = ET.SubElement(root, "body")
    for podcast in db.podcasts():
        ET.SubElement(
            body,
            "outline",
            type="rss",
            text=podcast.title or podcast.feed_url,
            title=podcast.title or podcast.feed_url,
            xmlUrl=podcast.feed_url,
            htmlUrl=podcast.link or "",
        )
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)
    return output


def import_opml(path):
    """Return unique, validated feed URLs from an OPML file."""
    path = Path(path)
    if path.stat().st_size > MAX_OPML_BYTES:
        raise ValueError("OPML file is too large.")
    try:
        parser = ET.XMLParser(resolve_entities=False)
    except TypeError:  # very old Python
        parser = ET.XMLParser()
    root = ET.parse(path, parser=parser).getroot()
    urls = []
    seen = set()
    for outline in root.iter("outline"):
        if len(seen) >= MAX_OPML_OUTLINES:
            break
        raw = outline.get("xmlUrl", "").strip()
        if not raw or raw in seen:
            continue
        seen.add(raw)
        try:
            urls.append(normalize_feed_url(raw))
        except ValueError:
            logger.warning("Skipping invalid OPML feed URL")
    return urls
