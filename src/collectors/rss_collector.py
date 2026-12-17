import hashlib
import re
from datetime import datetime, timezone

import feedparser

from src.utils.logger import get_logger

logger = get_logger(__name__)


def _parse_date(entry) -> datetime:
    """Parse a feedparser entry date into a UTC-aware datetime."""
    for attr in ("published_parsed", "updated_parsed"):
        value = getattr(entry, attr, None)
        if value:
            try:
                return datetime(*value[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
    return datetime.now(timezone.utc)


def _extract_image(entry) -> str | None:
    """Attempt to extract an image URL from a feedparser entry."""
    # Try media:content
    media_content = getattr(entry, "media_content", [])
    if media_content:
        for mc in media_content:
            if isinstance(mc, dict) and mc.get("type", "").startswith("image/"):
                url = mc.get("url")
                if url:
                    return url
        # Accept first media_content even without explicit type
        if isinstance(media_content[0], dict):
            url = media_content[0].get("url")
            if url:
                return url

    # Try enclosures
    enclosures = getattr(entry, "enclosures", [])
    if enclosures:
        for enc in enclosures:
            if isinstance(enc, dict) and "image" in enc.get("type", ""):
                url = enc.get("href") or enc.get("url")
                if url:
                    return url

    # Try media:thumbnail
    media_thumbnail = getattr(entry, "media_thumbnail", [])
    if media_thumbnail and isinstance(media_thumbnail[0], dict):
        url = media_thumbnail[0].get("url")
        if url:
            return url

    return None


def _clean_html(html: str) -> str:
    """Strip HTML tags and collapse whitespace."""
    if not html:
        return ""
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _make_id(url: str) -> str:
    """Create a stable 16-char hex ID from a URL."""
    clean = url.split("?")[0].lower().rstrip("/")
    return hashlib.sha256(clean.encode()).hexdigest()[:16]


def collect_feed(feed_config: dict, max_age_hours: int) -> list[dict]:
    """
    Fetch and parse a single RSS feed.

    Returns a list of article dicts filtered to max_age_hours.
    """
    url = feed_config["url"]
    source_name = feed_config["name"]
    source_weight = feed_config.get("weight", 1.0)
    language = feed_config.get("language", "en")

    parsed = feedparser.parse(
        url,
        request_headers={"User-Agent": "AIContentBot/1.0"},
    )

    if parsed.bozo and not parsed.entries:
        exc = parsed.get("bozo_exception", "unknown")
        # Shorten common parser errors
        msg = str(exc)
        if "syntax error" in msg.lower():
            msg = "invalid XML (feed may have moved or returns HTML)"
        elif "no element found" in msg.lower():
            msg = "empty response from server"
        logger.warning("Feed unavailable: %s — %s", source_name, msg)
        return []

    cutoff = datetime.now(timezone.utc)
    from datetime import timedelta
    cutoff = cutoff - timedelta(hours=max_age_hours)

    articles = []
    for entry in parsed.entries:
        link = getattr(entry, "link", None) or getattr(entry, "id", None)
        title = getattr(entry, "title", None)

        if not link or not title:
            continue

        published_at = _parse_date(entry)
        if published_at < cutoff:
            continue

        # Summary
        summary_raw = ""
        if hasattr(entry, "summary"):
            summary_raw = entry.summary
        elif hasattr(entry, "description"):
            summary_raw = entry.description
        summary = _clean_html(summary_raw)[:1000]

        # Body (full content if available, else summary)
        body = summary
        if hasattr(entry, "content") and entry.content:
            body_raw = entry.content[0].get("value", summary_raw)
            body = _clean_html(body_raw)[:3000]

        article = {
            "id": _make_id(link),
            "url": link,
            "title": title.strip(),
            "summary": summary,
            "body": body,
            "source_name": source_name,
            "source_weight": source_weight,
            "language": language,
            "published_at": published_at,
            "image_url": _extract_image(entry),
        }
        articles.append(article)

    return articles


def collect_all_feeds(feeds: list[dict], max_age_hours: int) -> list[dict]:
    """
    Collect articles from all configured feeds.

    Returns a combined list of article dicts.
    """
    all_articles = []
    for feed_config in feeds:
        try:
            results = collect_feed(feed_config, max_age_hours)
            logger.info(
                "%d articles from %s",
                len(results),
                feed_config["name"],
            )
            all_articles.extend(results)
        except Exception as exc:
            logger.error("Failed to collect feed %s: %s", feed_config.get("name"), exc)

    return all_articles
