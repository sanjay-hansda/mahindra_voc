"""RSS 2.0 / Atom reader for the news collector.

Uses conditional GET (ETag / Last-Modified, remembered in the http_cache
table) so polling an unchanged feed costs one tiny 304 response."""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

from ..articles import USER_AGENT
from ..normalize import now_iso

log = logging.getLogger(__name__)
NS = {"content": "http://purl.org/rss/1.0/modules/content/",
      "dc": "http://purl.org/dc/elements/1.1/",
      "atom": "http://www.w3.org/2005/Atom"}


class FeedError(RuntimeError):
    pass


def fetch(url: str, conn=None, conditional: bool = True) -> list[dict] | None:
    """Items of the feed, or None when it has not changed since the last call."""
    headers = {"User-Agent": USER_AGENT}
    cached = None
    if conn is not None and conditional:
        cached = conn.execute("SELECT etag, last_modified FROM http_cache WHERE url=?", (url,)).fetchone()
        if cached and cached["etag"]:
            headers["If-None-Match"] = cached["etag"]
        if cached and cached["last_modified"]:
            headers["If-Modified-Since"] = cached["last_modified"]
    r = requests.get(url, headers=headers, timeout=30)
    if r.status_code == 304:
        return None
    if r.status_code >= 400:
        raise FeedError(f"{url} -> HTTP {r.status_code}")
    if not r.content.strip():
        return []
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError as e:
        raise FeedError(f"{url} -> not a valid feed ({e})")
    if conn is not None:
        conn.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?)",
                     (url, r.headers.get("ETag"), r.headers.get("Last-Modified"), now_iso()))
    return parse(root)


def _date(s: str | None) -> str | None:
    if not s:
        return None
    try:
        return parsedate_to_datetime(s).isoformat()       # RSS: RFC 822
    except (TypeError, ValueError):
        return s.strip()                                   # Atom: already ISO 8601


def parse(root: ET.Element) -> list[dict]:
    out = []
    for it in root.iter("item"):                            # RSS 2.0
        src = it.find("source")
        out.append({
            "title": (it.findtext("title") or "").strip(),
            "link": (it.findtext("link") or "").strip(),
            "guid": (it.findtext("guid") or "").strip(),
            "published": _date(it.findtext("pubDate") or it.findtext("dc:date", namespaces=NS)),
            "description": it.findtext("description") or "",
            "content": it.findtext("content:encoded", namespaces=NS) or "",
            "author": it.findtext("dc:creator", namespaces=NS) or it.findtext("author"),
            "category": it.findtext("category"),
            "source": src.text if src is not None else None,
        })
    for it in root.iter(f"{{{NS['atom']}}}entry"):          # Atom
        link = it.find("atom:link[@rel='alternate']", NS)
        if link is None:                                    # (Elements are falsy, so no `or`)
            link = it.find("atom:link", NS)
        out.append({
            "title": (it.findtext("atom:title", namespaces=NS) or "").strip(),
            "link": link.get("href", "") if link is not None else "",
            "guid": (it.findtext("atom:id", namespaces=NS) or "").strip(),
            "published": _date(it.findtext("atom:published", namespaces=NS) or it.findtext("atom:updated", namespaces=NS)),
            "description": it.findtext("atom:summary", namespaces=NS) or "",
            "content": it.findtext("atom:content", namespaces=NS) or "",
            "author": it.findtext("atom:author/atom:name", namespaces=NS),
            "category": None, "source": None,
        })
    return out
