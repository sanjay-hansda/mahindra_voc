"""YouTube Data API v3: search videos per query, then pull top-level comments.

Quota (default 10,000 units/day): search.list = 100 units, commentThreads.list
= 1 unit. ~17 queries/run = ~1,700 + comments, so one run a day fits.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import requests

from ..config import env, queries
from . import model_queries

API = "https://www.googleapis.com/youtube/v3"
log = logging.getLogger(__name__)


class YouTubeError(RuntimeError):
    pass


def _get(path: str, **params) -> dict:
    params["key"] = env("YOUTUBE_API_KEY")
    r = requests.get(f"{API}/{path}", params=params, timeout=30)
    if r.status_code == 403 and "commentsDisabled" in r.text:
        return {"items": []}
    if r.status_code >= 400:
        raise YouTubeError(f"{path} {r.status_code}: {r.text[:300]}")
    return r.json()


def collect(days: int = 7) -> list[dict]:
    if not env("YOUTUBE_API_KEY"):
        raise YouTubeError("YOUTUBE_API_KEY is not set in .env")
    cfg = queries().get("youtube", {})
    after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    items: list[dict] = []
    seen_videos: set[str] = set()
    for q, product in model_queries("youtube"):
        res = _get("search", part="snippet", q=q, type="video", order="relevance",
                   maxResults=cfg.get("videos_per_query", 5), publishedAfter=after,
                   regionCode=cfg.get("region_code", "IN"),
                   relevanceLanguage=cfg.get("relevance_language", "en"))
        for v in res.get("items", []):
            vid = v["id"]["videoId"]
            if vid in seen_videos:
                continue
            seen_videos.add(vid)
            sn = v["snippet"]
            title = sn.get("title", "")
            items.append({
                "native_id": vid, "kind": "video",
                "url": f"https://www.youtube.com/watch?v={vid}",
                "author": sn.get("channelTitle"), "title": title,
                "text": sn.get("description", ""), "published_at": sn.get("publishedAt"),
                "query_product": product,
            })
            items.extend(_comments(vid, title, product, cfg.get("comments_per_video", 100)))
        log.info("youtube %r -> %d items so far", q, len(items))
    return items


def _comments(video_id: str, title: str, product: str | None, limit: int) -> list[dict]:
    out: list[dict] = []
    page = None
    while len(out) < limit:
        res = _get("commentThreads", part="snippet", videoId=video_id, order="relevance",
                   textFormat="plainText", maxResults=min(100, limit - len(out)),
                   **({"pageToken": page} if page else {}))
        for t in res.get("items", []):
            c = t["snippet"]["topLevelComment"]
            s = c["snippet"]
            out.append({
                "native_id": c["id"], "kind": "comment",
                "url": f"https://www.youtube.com/watch?v={video_id}&lc={c['id']}",
                "author": s.get("authorDisplayName"), "context": title,
                "text": s.get("textOriginal") or s.get("textDisplay"),
                "likes": s.get("likeCount", 0), "published_at": s.get("publishedAt"),
                "query_product": product,
            })
        page = res.get("nextPageToken")
        if not page:
            break
    return out
