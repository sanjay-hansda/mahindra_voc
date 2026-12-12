"""Web app: JSON API + static single-page dashboard.

    .venv\\Scripts\\python -m uvicorn app.server:app --reload --port 8000
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from voc import analytics, db, ingest
from voc.analytics import Filters
from voc.config import ROOT, catalog

STATIC = Path(__file__).parent / "static"

# The dashboard's Refresh button runs `python -m voc run` as a child process,
# so a long collection never blocks the API and a crash can't take it down.
_proc: subprocess.Popen | None = None
_proc_started: str | None = None


def _spawn(args: list[str], log_path: Path) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out = open(log_path, "w", encoding="utf-8")
    try:
        return subprocess.Popen(
            [sys.executable, "-m", "voc", *args], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        out.close()  # the child holds its own handle


app = FastAPI(title="Mahindra Voice of Customer")


@app.post("/api/ingest", status_code=202)
def start_ingest():
    global _proc, _proc_started
    if _proc is not None and _proc.poll() is None:
        raise HTTPException(409, "An ingestion started from the dashboard is already running.")
    held = ingest.read_lock()
    if held:
        raise HTTPException(409, f"An ingestion started from the {held.get('source', 'command line')} "
                                 f"at {held.get('started_at')} is still running.")
    channels = ingest.ready_channels()
    if not channels:
        raise HTTPException(400, "No channel has its API keys set.")
    with db.session() as conn:
        days = ingest.default_days(conn, channels)
    _proc = _spawn(["run", "--source", "dashboard"], ingest.UI_LOG)
    _proc_started = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return {"started_at": _proc_started, "channels": channels, "days": days}


@app.get("/api/ingest")
def ingest_status():
    running_here = _proc is not None and _proc.poll() is None
    held = ingest.read_lock()
    try:
        progress = ingest.parse_log(ingest.UI_LOG.read_text(encoding="utf-8", errors="replace"))
    except FileNotFoundError:
        progress = None
    external = bool(held) and held.get("source") != "dashboard" and not running_here
    with db.session() as conn:
        last = {r["channel"]: r["finished_at"] for r in conn.execute(
            "SELECT channel, MAX(finished_at) AS finished_at FROM ingest_runs "
            "WHERE status='ok' AND (message IS NULL OR message != 'sample data') GROUP BY channel")}
        ready = ingest.ready_channels()
        next_days = ingest.default_days(conn, ready) if ready else None
    return {
        "running": running_here or bool(held),
        "external": external,                       # started from the command line
        "source": (held or {}).get("source") or ("dashboard" if running_here else None),
        "started_at": (held or {}).get("started_at") or _proc_started,
        "exit_code": None if (_proc is None or running_here) else _proc.returncode,
        "progress": None if external else progress,
        "readiness": ingest.channel_readiness(),
        "last_ingest": last,
        "next_days": next_days,
    }


def _d(v: str | None) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise HTTPException(400, f"bad date {v!r}")


def _filters(bu, channel, voice, date_from, date_to, compare, cmp_from, cmp_to, product) -> Filters:
    if product and product not in catalog().products and product != catalog().company_id:
        raise HTTPException(404, f"unknown product {product}")
    if voice not in ("all", "public", "press"):
        raise HTTPException(400, f"bad voice {voice!r}")
    return Filters(bu=bu, channel=channel, voice=voice, date_from=_d(date_from), date_to=_d(date_to),
                   compare=compare, cmp_from=_d(cmp_from), cmp_to=_d(cmp_to),
                   product=None if product == catalog().company_id else product)


F = dict(bu=Query("all"), channel=Query("all"), voice=Query("all"), date_from=Query(None), date_to=Query(None),
         compare=Query("prev"), cmp_from=Query(None), cmp_to=Query(None), product=Query(None))


@app.get("/api/meta")
def get_meta():
    with db.session() as conn:
        return analytics.meta(conn)


@app.get("/api/tree")
def get_tree(bu: str = F["bu"], channel: str = F["channel"], voice: str = F["voice"], date_from: str | None = F["date_from"],
             date_to: str | None = F["date_to"], compare: str = F["compare"],
             cmp_from: str | None = F["cmp_from"], cmp_to: str | None = F["cmp_to"]):
    with db.session() as conn:
        return analytics.tree(conn, _filters(bu, channel, voice, date_from, date_to, compare, cmp_from, cmp_to, None))


@app.get("/api/node/{node_id}")
def get_node(node_id: str, bu: str = F["bu"], channel: str = F["channel"], voice: str = F["voice"],
             date_from: str | None = F["date_from"], date_to: str | None = F["date_to"],
             compare: str = F["compare"], cmp_from: str | None = F["cmp_from"], cmp_to: str | None = F["cmp_to"]):
    if node_id != catalog().company_id and node_id not in catalog().products:
        raise HTTPException(404, "unknown node")
    with db.session() as conn:
        return analytics.node_card(conn, _filters(bu, channel, voice, date_from, date_to, compare, cmp_from, cmp_to, None),
                                   node_id)


@app.get("/api/pulse")
def get_pulse(bu: str = F["bu"], channel: str = F["channel"], voice: str = F["voice"], date_from: str | None = F["date_from"],
              date_to: str | None = F["date_to"], compare: str = F["compare"], cmp_from: str | None = F["cmp_from"],
              cmp_to: str | None = F["cmp_to"], product: str | None = F["product"]):
    with db.session() as conn:
        return analytics.pulse(conn, _filters(bu, channel, voice, date_from, date_to, compare, cmp_from, cmp_to, product))


@app.get("/api/mentions")
def get_mentions(bu: str = F["bu"], channel: str = F["channel"], voice: str = F["voice"], date_from: str | None = F["date_from"],
                 date_to: str | None = F["date_to"], compare: str = F["compare"],
                 cmp_from: str | None = F["cmp_from"], cmp_to: str | None = F["cmp_to"],
                 product: str | None = F["product"], node: str | None = None, sentiment: str | None = None,
                 aspect: str | None = None, aspect_sentiment: str | None = None, q: str | None = None,
                 page: int = Query(1, ge=1), size: int = Query(25, ge=1, le=200)):
    with db.session() as conn:
        return analytics.mentions(conn, _filters(bu, channel, voice, date_from, date_to, compare, cmp_from, cmp_to, product),
                                  node=node, sentiment=sentiment, aspect=aspect,
                                  aspect_sentiment=aspect_sentiment, q=q, page=page, size=size)


@app.get("/api/coverage")
def get_coverage():
    with db.session() as conn:
        return analytics.coverage(conn)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
