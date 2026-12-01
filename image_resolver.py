"""Resolve preview image + description for an entry, with at most one request.

Order:
  Image:  1. enclosure type="image/*"  2. media:content/thumbnail  3. og:image
  Desc:   feed summary > og:description > first <p>

Feed links are attacker-controlled, so the scrape never trusts DNS: the host is
resolved once, every answer must be public, and the TCP connection is pinned to
the address that was checked (SNI and certificate checks still use the hostname).
"""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import logging
import socket
import ssl
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from fetcher import USER_AGENT, Entry, clean_summary

log = logging.getLogger(__name__)

_OG_IMAGE_VALUES = {"og:image", "twitter:image", "twitter:image:src"}
_OG_DESC_VALUES = {"og:description", "description", "twitter:description"}
_MAX_BYTES = 2_000_000
_MAX_REDIRECTS = 3


def _resolve_public_ip(host: str) -> str | None:
    """First address for host, or None if any answer is loopback/private/etc."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return None
    addresses = [info[4][0] for info in infos]
    for raw in addresses:
        ip = ipaddress.ip_address(raw)
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return None
    return addresses[0] if addresses else None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, ip: str, **kwargs):
        super().__init__(host, **kwargs)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, ip: str, **kwargs):
        super().__init__(host, **kwargs)
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _get_once(url: str, timeout: int) -> tuple[str | None, str | None]:
    """(html, redirect_url). html is None when the page is unusable."""
    parsed = urlparse(url)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host:
        return None, None

    ip = _resolve_public_ip(host)
    if not ip:
        log.warning("refusing non-public link: %s", url)
        return None, None

    secure = parsed.scheme == "https"
    port = parsed.port or (443 if secure else 80)
    path = urlunparse(("", "", parsed.path or "/", parsed.params, parsed.query, ""))
    headers = {
        "Host": host if port in (80, 443) else f"{host}:{port}",
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }

    if secure:
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(
            host, ip, port=port, timeout=timeout, context=ssl.create_default_context())
    else:
        conn = _PinnedHTTPConnection(host, ip, port=port, timeout=timeout)

    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        if resp.status in (301, 302, 303, 307, 308):
            location = resp.getheader("Location")
            return None, urljoin(url, location) if location else None
        if resp.status != 200:
            return None, None
        if "text/html" not in (resp.getheader("Content-Type") or "").lower():
            return None, None
        body = resp.read(_MAX_BYTES)
        if (resp.getheader("Content-Encoding") or "").lower() in ("gzip", "x-gzip"):
            body = gzip.decompress(body)
        return body.decode(resp.headers.get_content_charset() or "utf-8", "replace"), None
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        log.warning("failed to scrape %s: %s", url, exc)
        return None, None
    finally:
        conn.close()


def _scrape(url: str, timeout: int) -> str | None:
    """Fetch a page as text, following at most a few re-validated redirects."""
    for _ in range(_MAX_REDIRECTS + 1):
        html, redirect = _get_once(url, timeout)
        if not redirect:
            return html
        url = redirect
    return None


def resolve_preview(entry: Entry, timeout: int = 12) -> tuple[str | None, str]:
    """Return (image_url, description), scraping the link only if needed."""
    image = next((url for url in entry.image_urls if url), None)
    description = entry.summary if len(entry.summary) >= 20 else ""
    if (image and description) or not entry.link:
        return image, description

    html = _scrape(entry.link, timeout)
    if not html:
        return image, description

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("meta"):
        key = (tag.get("property") or tag.get("name") or "").strip().lower()
        content = (tag.get("content") or "").strip()
        if not content:
            continue
        if not image and key in _OG_IMAGE_VALUES:
            image = content
        elif not description and key in _OG_DESC_VALUES:
            description = clean_summary(content)
        if image and description:
            return image, description

    if not image:
        link_tag = soup.find("link", rel="image_src")
        if link_tag and link_tag.get("href"):
            image = link_tag["href"]

    if not description:
        p = soup.find("p")
        if p:
            description = clean_summary(p.get_text().strip())

    return image, description
