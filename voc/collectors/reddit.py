"""Reddit official API (app-only OAuth). Searches the configured subreddits
for each query, then pulls top-level comments of matching posts."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests

from ..config import env, queries
from . import model_queries

log = logging.getLogger(__name__)


class RedditError(RuntimeError):
    pass


class _Client:
    def __init__(self):
        cid, secret = env("REDDIT_CLIENT_ID"), env("REDDIT_CLIENT_SECRET")
        if not cid or not secret:
            raise RedditError("REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET are not set in .env")
        self.ua = env("REDDIT_USER_AGENT", "mahindra-voc/0.1")
        r = requests.post("https://www.reddit.com/api/v1/access_token",
                          auth=(cid, secret), data={"grant_type": "client_credentials"},
                          headers={"User-Agent": self.ua}, timeout=30)
        if r.status_code >= 400:
            raise RedditError(f"auth {r.status_code}: {r.text[:200]}")
        self.token = r.json()["access_token"]

    def get(self, path: str, **params):
        for attempt in range(3):
            r = requests.get(f"https://oauth.reddit.com{path}", params=params, timeout=30,
                             headers={"Authorization": f"bearer {self.token}", "User-Agent": self.ua})
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise RedditError(f"{path} {r.status_code}: {r.text[:200]}")
            # stay well under the 100 req/min free limit
            time.sleep(0.7)
            return r.json()
        raise RedditError(f"{path}: rate limited")


def _iso(ts) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).replace(microsecond=0).isoformat() if ts else None


def _window(days: int) -> str:
    return "day" if days <= 1 else "week" if days <= 7 else "month" if days <= 31 else "year"


def collect(days: int = 7) -> list[dict]:
    cfg = queries().get("reddit", {})
    client = _Client()
    subs = "+".join(cfg.get("subreddits", []))
    cutoff = time.time() - days * 86400
    items: list[dict] = []
    seen: set[str] = set()
    for q, product in model_queries("reddit"):
        res = client.get(f"/r/{subs}/search", q=q, restrict_sr=1, sort="new",
                         t=_window(days), limit=cfg.get("posts_per_query", 25))
        for child in res.get("data", {}).get("children", []):
            p = child["data"]
            if p["id"] in seen or p.get("created_utc", 0) < cutoff:
                continue
            seen.add(p["id"])
            title = p.get("title", "")
            items.append({
                "native_id": p["id"], "kind": "post",
                "url": "https://www.reddit.com" + p.get("permalink", ""),
                "author": p.get("author"), "title": title, "text": p.get("selftext", ""),
                "likes": p.get("score", 0), "published_at": _iso(p.get("created_utc")),
                "query_product": product,
            })
            items.extend(_comments(client, p["id"], title, product,
                                   cfg.get("comments_per_post", 50)))
        log.info("reddit %r -> %d items so far", q, len(items))
    return items


def _comments(client: _Client, post_id: str, title: str, product, limit: int) -> list[dict]:
    res = client.get(f"/comments/{post_id}", limit=limit, depth=1, sort="top")
    out = []
    if not isinstance(res, list) or len(res) < 2:
        return out
    for child in res[1]["data"]["children"]:
        if child.get("kind") != "t1":
            continue
        c = child["data"]
        if c.get("body") in (None, "[deleted]", "[removed]"):
            continue
        out.append({
            "native_id": c["id"], "kind": "comment",
            "url": "https://www.reddit.com" + c.get("permalink", ""),
            "author": c.get("author"), "context": title, "text": c.get("body"),
            "likes": c.get("score", 0), "published_at": _iso(c.get("created_utc")),
            "query_product": product,
        })
    return out
