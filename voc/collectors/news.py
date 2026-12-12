"""News from two kinds of source:

1. Publisher RSS feeds (config/queries.yaml news.feeds): direct article links.
   Items that name Mahindra or a catalog model are kept; the full article text
   comes from the feed itself when it carries it, otherwise from the article
   page via the polite fetcher in voc/articles.py.
2. Google News search (English + Hindi India editions): wide discovery across
   hundreds of publishers, but headline + snippet only — its links point at
   Google, not the publisher, so no full text.

The same story found in both is kept once, preferring the publisher-feed copy.
An older headline-only row that a feed now carries in full is upgraded in place
and sent back for re-scoring."""
from __future__ import annotations

import hashlib
import html
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import requests

from ..articles import MAX_BODY, Fetcher
from ..config import queries
from ..normalize import clean, tag_products, to_utc_iso
from . import model_queries, rss

log = logging.getLogger(__name__)
# Classified / listing pages: no opinion, only noise in the share maths.
LISTING_RE = re.compile(r"(second[- ]hand|used .* for sale|for sale at rs|for sale in|"
                        r"पुराना .*बिक्री|बिक्री के लिए|सेकंड हैंड|image gallery)", re.I)
EDITIONS = [("en-IN", "IN", "IN:en"), ("hi", "IN", "IN:hi")]
FEED_BODY_MIN = 800      # feed content longer than this counts as the full article
EXCERPT = 600            # characters shown on the dashboard


def _when(days: int) -> str:
    return f"{days}d" if days <= 30 else f"{max(1, days // 30)}m"


def _nid(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def title_key(title: str | None, publisher: str | None = None) -> str:
    """Normalised headline, used to spot one story arriving by two routes."""
    t = (title or "").strip()
    if publisher and t.endswith(f" - {publisher}"):
        t = t[: -len(publisher) - 3]
    t = re.sub(r"(\.\.\.|…)$", "", t)
    return re.sub(r"[^a-z0-9ऀ-ॿ]+", "", t.lower())


def _same_as_title(text: str, title: str) -> bool:
    k = title_key(text)
    return not k or k == title_key(title) or len(k) < 40


def _excerpt(text: str, title: str | None = None) -> str:
    if title and text.startswith(title):
        text = text[len(title):].lstrip(" -–—:|") or text  # extractor often repeats the headline
    if len(text) <= EXCERPT:
        return text
    cut = text[:EXCERPT].rsplit(" ", 1)[0]
    return cut + "…"


# ------------------------------------------------------------ publisher feeds --

def _from_feeds(cfg: dict, since: datetime) -> list[dict]:
    out: list[dict] = []
    for feed in cfg.get("feeds") or []:
        name, url = feed["name"], feed["url"]
        try:
            entries = rss.fetch(url, conn=None)  # feeds are small; always read whole
        except (rss.FeedError, requests.RequestException) as e:
            log.warning("feed %s unavailable: %s", name, e)
            continue
        kept = 0
        for e in entries or []:
            link = e["link"] or e["guid"]
            title = clean(html.unescape(e["title"]))  # some feeds double-escape (&amp;rsquo;)
            if not link.startswith("http") or not title or LISTING_RE.search(title):
                continue
            published = to_utc_iso(e["published"])
            if published and datetime.fromisoformat(published) < since:
                continue
            desc, content = clean(e["description"]), clean(e["content"])
            if _same_as_title(desc, title):
                desc = ""  # some feeds (Cartoq) repeat the headline as the summary
            body = content if len(content) >= FEED_BODY_MIN else None
            products, brand = tag_products(f"{title} {desc} {(body or '')[:1500]}")
            if not products and not brand:
                continue  # feed covers every carmaker; keep only Mahindra stories
            out.append({
                "native_id": _nid(link), "kind": "article", "url": link, "author": name,
                "title": title, "text": _excerpt(desc or body or title, title),
                "body": body[:MAX_BODY] if body else None,
                "body_status": "feed" if body else None,
                "published_at": published, "voice": "press",
            })
            kept += 1
        log.info("news '%s' -> %d items so far", name, len(out))
        log.debug("%s: %d entries, %d about Mahindra", name, len(entries or []), kept)
    return out


# ----------------------------------------------------------------- Google News --

def _from_google_news(cfg: dict, days: int) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    editions = EDITIONS if cfg.get("hindi", True) else EDITIONS[:1]
    for q, product in model_queries("news"):
        for hl, gl, ceid in editions:
            url = (f"https://news.google.com/rss/search?q={quote_plus(q)}+when:{_when(days)}"
                   f"&hl={hl}&gl={gl}&ceid={ceid}")
            try:
                entries = rss.fetch(url, conn=None)
            except (rss.FeedError, requests.RequestException) as e:
                log.warning("google news %s: %s", q, e)
                continue
            for e in entries or []:
                if LISTING_RE.search(e["title"]) or not e["link"]:
                    continue
                nid = _nid(e["link"])
                if nid in seen:
                    continue
                seen.add(nid)
                pub = e["source"]
                title = e["title"]
                if pub and title.endswith(f" - {pub}"):
                    title = title[: -len(pub) - 3]
                out.append({
                    "native_id": nid, "kind": "article", "url": e["link"], "author": pub,
                    "title": title, "text": e["description"],
                    "published_at": e["published"], "query_product": product,
                    "body_status": "google-news", "voice": "press",
                })
            time.sleep(0.5)
        log.info("news '%s' -> %d items so far", q, len(out))
    return out


# --------------------------------------------------------------------- collect --

def collect(days: int = 7, conn=None) -> list[dict]:
    cfg = queries().get("news", {})
    window = max(days, int(cfg.get("feed_window_days", 30)))
    since = datetime.now(timezone.utc) - timedelta(days=window)

    # what the database already holds: ids, and headlines (to catch the same
    # story under a different link)
    known_ids: set[str] = set()
    known_titles: dict[str, tuple[str, str | None]] = {}
    if conn is not None:
        for r in conn.execute("SELECT id, title, author, body_status FROM mentions WHERE channel='news'"):
            known_ids.add(r["id"])
            known_titles.setdefault(title_key(r["title"], r["author"]), (r["id"], r["body_status"]))

    feed_items = _from_feeds(cfg, since)
    gn_items = _from_google_news(cfg, days)

    items: list[dict] = []
    upgrades: list[tuple[str, dict]] = []   # (existing headline-only row, feed copy)
    taken: set[str] = set()
    for it in feed_items + gn_items:        # feeds first: they win a tie
        key = title_key(it["title"])
        if f"news:{it['native_id']}" in known_ids or (key and key in taken):
            continue
        if key in known_titles:
            row_id, status = known_titles[key]
            if status == "google-news" and it.get("body_status") != "google-news":
                upgrades.append((row_id, it))
            continue
        if key:
            taken.add(key)
        items.append(it)

    # full text for feed articles that did not carry it
    need = [it for it in items + [u for _, u in upgrades]
            if not it.get("body") and it.get("body_status") != "google-news"]
    if need and cfg.get("fetch_full_text", True):
        log.info("news: reading full text of %d articles", len(need))
        got = Fetcher().fetch_many([it["url"] for it in need])
        for it in need:
            text, status = got[it["url"]]
            it["body"], it["body_status"] = text, status
            if text and _same_as_title(it["text"], it["title"]):
                it["text"] = _excerpt(text, it["title"])  # show the article's opening, not the headline twice
        tally: dict[str, int] = {}
        for it in need:
            tally[it["body_status"]] = tally.get(it["body_status"], 0) + 1
        log.info("news: full text %s", ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))

    if conn is not None and upgrades:
        n = 0
        for row_id, it in upgrades:
            if not it.get("body"):
                continue
            conn.execute("""UPDATE mentions SET url=?, title=?, body=?, body_status=?, text=?, relevant=NULL
                            WHERE id=?""", (it["url"], it["title"], it["body"], it["body_status"],
                                            _excerpt(it["body"], it["title"]), row_id))
            n += 1
        log.info("news: %d headline-only articles upgraded to full text (will be re-scored)", n)
    return items
