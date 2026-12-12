"""SQLite storage. One row per unique mention; aspects and product tags in
child tables (one mention -> many aspects, BRD §3 'Mention')."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS mentions (
    id            TEXT PRIMARY KEY,        -- '<channel>:<native id>'
    channel       TEXT NOT NULL,
    kind          TEXT,                    -- video | comment | post | article
    url           TEXT,
    author        TEXT,
    title         TEXT,                    -- post/video/article title
    context       TEXT,                    -- parent title for comments
    text          TEXT,
    lang          TEXT,
    market        TEXT DEFAULT 'IN',
    likes         INTEGER DEFAULT 0,
    published_at  TEXT,                    -- ISO8601 UTC; analysis time if undated
    undated       INTEGER DEFAULT 0,       -- 1 = no publish time from source (BRD §8.5)
    collected_at  TEXT NOT NULL,
    content_hash  TEXT,
    is_sample     INTEGER DEFAULT 0,       -- 1 = synthetic demo data, never real
    -- tagging
    brand_only    INTEGER DEFAULT 0,
    tagged        INTEGER DEFAULT 0,
    -- scoring
    relevant      INTEGER,                 -- NULL = not scored yet
    overall_sentiment TEXT,
    overall_score REAL,                    -- -1 .. 1
    confidence    REAL,                    -- 0 .. 1
    scored_by     TEXT,
    scored_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_m_pub ON mentions(published_at);
CREATE INDEX IF NOT EXISTS ix_m_channel ON mentions(channel);
CREATE INDEX IF NOT EXISTS ix_m_hash ON mentions(content_hash);

CREATE TABLE IF NOT EXISTS mention_products (
    mention_id TEXT NOT NULL REFERENCES mentions(id) ON DELETE CASCADE,
    product_id TEXT NOT NULL,
    PRIMARY KEY (mention_id, product_id)
);
CREATE INDEX IF NOT EXISTS ix_mp_product ON mention_products(product_id);

CREATE TABLE IF NOT EXISTS mention_aspects (
    mention_id TEXT NOT NULL REFERENCES mentions(id) ON DELETE CASCADE,
    aspect     TEXT NOT NULL,
    sentiment  TEXT NOT NULL,
    score      REAL,
    PRIMARY KEY (mention_id, aspect)
);
CREATE INDEX IF NOT EXISTS ix_ma_aspect ON mention_aspects(aspect);

CREATE TABLE IF NOT EXISTS ingest_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel     TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    fetched     INTEGER DEFAULT 0,
    inserted    INTEGER DEFAULT 0,
    status      TEXT,
    message     TEXT
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


# Columns added after the first release; added in place on existing databases.
_NEW_COLUMNS = {
    "body": "TEXT",          # full article / forum post, used for scoring only (never shown in full)
    "body_status": "TEXT",   # feed | fetched | robots | blocked | too-short | error | google-news
    "voice": "TEXT",         # public | press  (BRD: what the public says vs what the press writes)
}


def voice_for(channel: str, kind: str | None) -> str:
    """Public voice = individuals (comments, posts, forum threads).
    Press & creators = publishers and channels (news articles, video descriptions)."""
    if channel == "news" or kind in ("article", "video"):
        return "press"
    return "public"


def _migrate(conn: sqlite3.Connection) -> None:
    have = {r[1] for r in conn.execute("PRAGMA table_info(mentions)")}
    for col, typ in _NEW_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE mentions ADD COLUMN {col} {typ}")
    if "voice" not in have:
        conn.execute("""UPDATE mentions SET voice = CASE
                          WHEN channel = 'news' OR kind IN ('article', 'video') THEN 'press'
                          ELSE 'public' END""")
        conn.execute("UPDATE mentions SET body_status = 'google-news' "
                     "WHERE channel = 'news' AND url LIKE 'https://news.google.com/%'")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_m_voice ON mentions(voice)")
        conn.commit()
    conn.execute("""CREATE TABLE IF NOT EXISTS http_cache (
                      url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT, checked_at TEXT)""")


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
