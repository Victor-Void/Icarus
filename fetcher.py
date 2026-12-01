"""Feed fetching and entry normalization using feedparser."""

from __future__ import annotations

import html as html_mod
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import feedparser
import requests

log = logging.getLogger(__name__)

# A browser UA: several feeds (VentureBeat, some Cloudflare sites) return 429
# for anything that looks like a bot.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


@dataclass
class Entry:
    site_name: str
    feed_url: str
    guid: str
    title: str
    link: str
    summary: str = ""
    published: datetime | None = None
    image_urls: list[str] = field(default_factory=list)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _entry_guid(entry: feedparser.FeedParserDict, feed_url: str) -> str:
    for key in ("id", "guid"):
        value = entry.get(key)
        if value:
            return str(value)
    return f"{feed_url}#{entry.get('link', '')}"


def _entry_link(entry: feedparser.FeedParserDict) -> str:
    link = entry.get("link", "")
    if not link and entry.get("links"):
        for l in entry["links"]:
            if l.get("rel") in (None, "alternate", "self") and l.get("href"):
                link = l["href"]
                break
    return str(link)


def _entry_published(entry: feedparser.FeedParserDict) -> datetime | None:
    struct = entry.get("published_parsed") or entry.get("updated_parsed")
    if not struct:
        return None
    try:
        return datetime(*struct[:6], tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _entry_images(entry: feedparser.FeedParserDict) -> list[str]:
    urls: list[str] = []
    for enc in entry.get("enclosures", []) or []:
        if str(enc.get("type", "")).lower().startswith("image/"):
            url = enc.get("href") or enc.get("url")
            if url:
                urls.append(str(url))
    for key in ("media_content", "media_thumbnail"):
        for item in entry.get(key, []) or []:
            url = item.get("url")
            if url and str(url) not in urls:
                urls.append(str(url))
    return urls


def truncate(text: str, length: int) -> str:
    text = " ".join(text.split())
    return text[: length - 1] + "\u2026" if len(text) > length else text


_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(value: str) -> str:
    value = _TAG_RE.sub(" ", value)
    return html_mod.unescape(value)


def clean_summary(summary: str) -> str:
    cleaned = truncate(strip_html(summary), 300)
    return cleaned if len(cleaned) >= 20 else ""


def _parse_feed(feed_url: str, timeout: int):
    """Fetch bytes with a real timeout, then parse (feedparser has no timeout)."""
    return feedparser.parse(fetch(feed_url, timeout=timeout).content)


def fetch_feed(feed_url: str, timeout: int = 15) -> list[Entry]:
    """Fetch a feed and return normalized entries, newest first."""
    parsed = None
    for attempt in range(2):
        try:
            parsed = _parse_feed(feed_url, timeout)
        except requests.RequestException as exc:  # HTTP error, timeout, bad TLS...
            parsed = None
            log.warning("feed request failed%s: %s (%s)",
                        " (retrying)" if attempt == 0 else "", feed_url, exc)
        if parsed is not None and parsed.entries:
            break
        if attempt == 0:
            time.sleep(2)
    if parsed is None:
        raise ValueError(f"feed not reachable: {feed_url}")
    if not parsed.entries:
        raise ValueError(f"feed not parseable or empty: {feed_url} ({parsed.get('bozo_exception')})")

    feed_title = parsed.feed.get("title", feed_url)
    entries: list[Entry] = []
    seen: set[str] = set()

    for item in parsed.entries:
        guid = _entry_guid(item, feed_url)
        if guid in seen:
            continue
        seen.add(guid)
        link = _entry_link(item)
        entries.append(
            Entry(
                site_name=feed_title,
                feed_url=feed_url,
                guid=guid,
                title=truncate(strip_html(item.get("title", "").strip()) or "(no title)", 250),
                link=link,
                summary=clean_summary(item.get("summary", "") or item.get("description", "") or ""),
                published=_entry_published(item),
                image_urls=_entry_images(item),
            )
        )

    entries.sort(key=lambda e: e.published or _now(), reverse=True)
    return entries


def fetch(url: str, timeout: int = 15, **kwargs) -> requests.Response:
    """Thin wrapper over requests with a default UA and timeout."""
    kwargs.setdefault("headers", {})["User-Agent"] = USER_AGENT
    kwargs.setdefault("timeout", timeout)
    resp = requests.get(url, **kwargs)
    resp.raise_for_status()
    return resp
