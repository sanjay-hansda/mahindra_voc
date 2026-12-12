"""Shared ingestion helpers for the CLI and the dashboard's Refresh button:
which channels are ready, how many days to fetch, a lock so only one
ingestion runs at a time, and progress parsed from the run log."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone

from .config import DATA_DIR, ROOT, env

LOCK = DATA_DIR / "ingest.lock"
UI_LOG = DATA_DIR / "ingest-ui.log"
STALE_AFTER = timedelta(hours=3)
LABELS = {"youtube": "YouTube", "reddit": "Reddit", "news": "News", "teambhp": "Team-BHP"}
FILE_CHANNELS = {"teambhp"}  # filled from files on disk: "days" doesn't apply


def channel_readiness() -> dict[str, dict]:
    """Per collectable channel: can it run, and if not, why."""
    from .collectors import teambhp_import
    out = {
        "youtube": (bool(env("YOUTUBE_API_KEY")), "YOUTUBE_API_KEY not set"),
        "reddit": (bool(env("REDDIT_CLIENT_ID") and env("REDDIT_CLIENT_SECRET")),
                   "REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET not set"),
        "news": (True, ""),
        "teambhp": (teambhp_import.has_files(), "no Team-BHP files in " + ", ".join(
            str(d.relative_to(ROOT) if d.is_relative_to(ROOT) else d) for d in teambhp_import.folders())),
    }
    return {ch: {"ready": ok, "reason": "" if ok else why} for ch, (ok, why) in out.items()}


def ready_channels() -> list[str]:
    return [ch for ch, r in channel_readiness().items() if r["ready"]]


def default_days(conn, channels: list[str]) -> int:
    """Days to fetch so nothing is missed since the last successful run of
    any of these channels: 7 if a channel never ran, never more than 30."""
    oldest = None
    for ch in channels:
        if ch in FILE_CHANNELS:
            continue
        row = conn.execute("SELECT MAX(finished_at) FROM ingest_runs WHERE channel=? AND status='ok' "
                           "AND (message IS NULL OR message != 'sample data')", (ch,)).fetchone()
        if not row or not row[0]:
            return 7
        t = datetime.fromisoformat(row[0])
        oldest = t if oldest is None or t < oldest else oldest
    if oldest is None:
        return 7
    gap = (datetime.now(timezone.utc) - oldest).days + 1
    return max(1, min(30, gap))


# --------------------------------------------------------------------- lock --

def read_lock() -> dict | None:
    """The active lock, or None. A lock older than STALE_AFTER is ignored
    (a crashed run must not block ingestion forever)."""
    try:
        info = json.loads(LOCK.read_text(encoding="utf-8"))
        started = datetime.fromisoformat(info["started_at"])
    except (FileNotFoundError, ValueError, KeyError):
        return None
    if datetime.now(timezone.utc) - started > STALE_AFTER:
        return None
    return info


def acquire(source: str) -> bool:
    if read_lock():
        return False
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(json.dumps({
        "pid": os.getpid(), "source": source,
        "started_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }), encoding="utf-8")
    return True


def release() -> None:
    try:
        info = json.loads(LOCK.read_text(encoding="utf-8"))
        if info.get("pid") == os.getpid():
            LOCK.unlink()
    except (FileNotFoundError, ValueError):
        pass


# ----------------------------------------------------------------- progress --

_COLLECTING = re.compile(r"collectors\.(\w+): \w+ '(.+)' -> (\d+) items so far")
_READING = re.compile(r"collectors\.(\w+): \w+: reading full text of (\d+) articles")
_FILES = re.compile(r"reading (\d+) Team-BHP pages")
_CH_DONE = re.compile(r"voc: (\w+): fetched (\d+), new (\d+)")
_CH_FAIL = re.compile(r"voc: (\w+) failed: (.+)")
_SCORING = re.compile(r"scored (\d+) / (\d+) \(([\w-]+)\)")
_SCORED = re.compile(r"scored (\d+) mentions with ([\w-]+) scorer")
_LOCKED = re.compile(r"another ingestion is running")


def parse_log(text: str) -> dict:
    """Turn a run log into {phase, detail, channels{}, scored, scorer, errors[]}."""
    out = {"phase": "starting", "detail": "Starting…", "channels": {}, "scored": None,
           "scorer": None, "errors": []}
    for line in text.splitlines():
        if m := _COLLECTING.search(line):
            ch, _q, n = m.groups()
            out["phase"] = "collecting"
            out["detail"] = f"Collecting {LABELS.get(ch, ch)}… {int(n):,} items"
        elif m := _READING.search(line):
            ch, n = m.groups()
            out["phase"] = "collecting"
            out["detail"] = f"Reading {int(n):,} {LABELS.get(ch, ch)} articles in full"
        elif m := _FILES.search(line):
            out["phase"] = "collecting"
            out["detail"] = f"Reading {int(m.group(1)):,} Team-BHP pages"
        elif m := _CH_DONE.search(line):
            ch, fetched, new = m.groups()
            out["channels"][ch] = {"fetched": int(fetched), "new": int(new)}
        elif m := _CH_FAIL.search(line):
            ch, err = m.groups()
            out["channels"][ch] = {"error": err[:300]}
            out["errors"].append(f"{ch}: {err[:300]}")
        elif m := _SCORING.search(line):
            a, b, by = m.groups()
            out["phase"] = "scoring"
            out["detail"] = f"Scoring {int(a):,} of {int(b):,} new mentions"
        elif m := _SCORED.search(line):
            out["scored"], out["scorer"] = int(m.group(1)), m.group(2)
            out["phase"], out["detail"] = "done", "Finished"
        elif _LOCKED.search(line):
            out["errors"].append("Another ingestion was already running.")
        elif " ERROR " in line and "failed:" not in line:
            out["errors"].append(line.split(" ERROR ", 1)[1][:300])
    return out
