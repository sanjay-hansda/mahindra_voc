"""Turns raw collector items into mention rows: cleaning, language, dedupe
hash, and product tagging against the Company catalog."""
from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timezone

from .config import catalog

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def to_utc_iso(value: str | None) -> str | None:
    """Any ISO timestamp -> 'YYYY-MM-DDTHH:MM:SS+00:00' so string order = time order."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def clean(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", text))
    return _WS_RE.sub(" ", text).strip()


def detect_lang(text: str) -> str:
    """English / Hindi split (BRD §4.1). Devanagari -> hi; Romanised Hindi
    ('Hinglish') stays 'en' — Claude scoring reads it fine either way."""
    if not text:
        return "und"
    dev = len(_DEVANAGARI.findall(text))
    return "hi" if dev >= max(3, len(text) * 0.15) else "en"


def content_hash(text: str) -> str:
    norm = re.sub(r"[^a-z0-9ऀ-ॿ]+", "", text.lower())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- tagging --

_WORD = re.compile(r"\w+")


def _alias_patterns():
    """(pattern, product id, words) per alias. A match is never preceded or followed by
    a word character, so each word of the alias stands whole in the text: the pattern
    only needs running on texts holding all of its words (most texts hold none)."""
    cat = catalog()
    pairs = [(a, pid) for pid, p in cat.products.items() for a in p.aliases]
    pairs.sort(key=lambda x: -len(x[0]))  # longest first: "thar roxx" before "thar"
    return [(re.compile(r"(?<![\w])" + re.escape(a) + r"(?![\w])"), pid, frozenset(_WORD.findall(a)))
            for a, pid in pairs]


_PATTERNS = None
_BRAND_RE = None


def tag_products(*texts: str) -> tuple[set[str], bool]:
    """Return (product ids, brand_mentioned) for the first text that names a
    product. Texts are tried in order: the mention itself, then its context
    (video / post title), so a comment on a Thar video counts for Thar."""
    global _PATTERNS, _BRAND_RE
    if _PATTERNS is None:
        _PATTERNS = _alias_patterns()
        cat = catalog()
        _BRAND_RE = re.compile("|".join(
            r"(?<![\w])" + re.escape(a) + r"(?![\w])" for a in sorted(cat.company_aliases, key=len, reverse=True)))
    brand = False
    for t in texts:
        if not t:
            continue
        low = t.lower()
        words = set(_WORD.findall(low))
        taken: list[bool] | None = None
        found: set[str] = set()
        for rx, pid, need in _PATTERNS:
            if not need <= words:
                continue
            for m in rx.finditer(low):
                if taken is None:
                    taken = [False] * len(low)
                if any(taken[m.start():m.end()]):
                    continue
                for i in range(m.start(), m.end()):
                    taken[i] = True
                found.add(pid)
        brand = brand or bool(_BRAND_RE.search(low))
        if found:
            return found, True
    return set(), brand


def retag(conn) -> int:
    """Re-run product tagging on every stored mention with the current catalog
    (after a model is added or its aliases change). Same rule as store():
    a mention whose text names no model keeps its tags, which may have come
    from a model-specific search. Returns the number of mentions re-tagged."""
    global _PATTERNS
    _PATTERNS = None
    changed = 0
    for r in conn.execute("SELECT id, title, text, context, body FROM mentions").fetchall():
        products, _brand = tag_products(f"{r['title'] or ''} {r['text'] or ''} {(r['body'] or '')[:1500]}",
                                        r["context"])
        if not products:
            continue
        old = {x[0] for x in conn.execute("SELECT product_id FROM mention_products WHERE mention_id=?", (r["id"],))}
        if products == old:
            continue
        conn.execute("DELETE FROM mention_products WHERE mention_id=?", (r["id"],))
        conn.executemany("INSERT INTO mention_products VALUES (?,?)", [(r["id"], p) for p in products])
        conn.execute("UPDATE mentions SET brand_only=0 WHERE id=?", (r["id"],))
        changed += 1
    conn.commit()
    return changed


def store(conn, items: list[dict], channel: str) -> int:
    """Insert new mentions (dedupe by id and by identical text). Returns
    number inserted."""
    inserted = 0
    collected = now_iso()
    from .db import voice_for
    for it in items:
        text = clean(it.get("text"))
        title = clean(it.get("title"))
        shown = text or title
        if not shown:
            continue
        mid = f"{channel}:{it['native_id']}"
        if conn.execute("SELECT 1 FROM mentions WHERE id=?", (mid,)).fetchone():
            continue
        h = content_hash(shown)
        if len(shown) > 40 and conn.execute(
                "SELECT 1 FROM mentions WHERE content_hash=? AND channel=?", (h, channel)).fetchone():
            continue  # copy-paste spam / cross-posted duplicate
        context = clean(it.get("context"))
        full = clean(it.get("body")) or None  # full article / post, scoring only
        # tag on the visible text plus the article's opening (its main subject),
        # not the whole body, so a passing mention doesn't tag every model
        products, brand = tag_products(f"{title} {text} {(full or '')[:1500]}", context)
        if not products and not brand and it.get("query_product"):
            # Found by a model-specific query but the text never names it:
            # keep it, tagged to the queried model, scoring checks relevance.
            products = {it["query_product"]}
        published = to_utc_iso(it.get("published_at"))
        conn.execute(
            """INSERT INTO mentions (id, channel, kind, url, author, title, context, text,
               lang, likes, published_at, undated, collected_at, content_hash,
               brand_only, tagged, body, body_status, voice)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)""",
            (mid, channel, it.get("kind"), it.get("url"), it.get("author"), title, context,
             text, detect_lang(full or shown), int(it.get("likes") or 0),
             published or collected, 0 if published else 1, collected, h,
             1 if (brand and not products) else 0,
             full, it.get("body_status"), it.get("voice") or voice_for(channel, it.get("kind"))))
        for pid in products:
            conn.execute("INSERT OR IGNORE INTO mention_products VALUES (?,?)", (mid, pid))
        inserted += 1
    return inserted
