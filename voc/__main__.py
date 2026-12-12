"""Command line:

    python -m voc collect [--channels youtube,reddit,news,teambhp] [--days 7]
    python -m voc score [--limit N] [--offline]
    python -m voc run [--days N]            # collect + score (daily job / UI button)
                                            # defaults: channels with keys, days since last run;
                                            # Team-BHP: its folders, when a file was added or changed
    python -m voc stats
    python -m voc retag                     # re-apply catalog.yaml to stored mentions
    python -m voc import-teambhp [folders] [--since YYYY-MM-DD] [--dry-run] [--no-score]
                                            # Team-BHP pages -> Team-BHP channel (no web requests);
                                            # default: the folders in config/queries.yaml
    python -m voc seed-sample               # synthetic demo data (flagged)
    python -m voc purge-sample
"""
from __future__ import annotations

import argparse
import logging
import sys
import traceback

from . import db, ingest, sample, scoring
from .normalize import now_iso, store

log = logging.getLogger("voc")


def collect(channels: list[str], days: int) -> None:
    import inspect

    from .collectors import news, reddit, teambhp_import, youtube
    mods = {"youtube": youtube, "reddit": reddit, "news": news, "teambhp": teambhp_import}
    with db.session() as conn:
        for ch in channels:
            if ch not in mods:
                log.warning("no collector for %s (collectors: %s)", ch, ", ".join(sorted(mods)))
                continue
            run_id = conn.execute("INSERT INTO ingest_runs (channel, started_at, status) VALUES (?,?, 'running')",
                                  (ch, now_iso())).lastrowid
            conn.commit()
            try:
                fn = mods[ch].collect
                # collectors that dedupe against the database / remember feed ETags get the connection
                items = fn(days, conn=conn) if "conn" in inspect.signature(fn).parameters else fn(days)
                n = store(conn, items, ch)
                conn.execute("UPDATE ingest_runs SET finished_at=?, fetched=?, inserted=?, status='ok' WHERE id=?",
                             (now_iso(), len(items), n, run_id))
                log.info("%s: fetched %d, new %d", ch, len(items), n)
            except Exception as e:  # one channel failing must not stop the others
                conn.rollback()  # e.g. don't keep a feed ETag whose items were never stored
                conn.execute("UPDATE ingest_runs SET finished_at=?, status='error', message=? WHERE id=?",
                             (now_iso(), str(e)[:500], run_id))
                log.error("%s failed: %s", ch, e)
                log.debug(traceback.format_exc())
            conn.commit()


def score(limit: int | None, offline: bool) -> None:
    with db.session() as conn:
        n, by = scoring.run(conn, limit, force_offline=offline)
        log.info("scored %d mentions with %s scorer", n, by)


def stats() -> None:
    with db.session() as conn:
        for r in conn.execute("""SELECT channel, COUNT(*) n, SUM(relevant IS NULL) unscored,
                                 SUM(relevant=0) irrelevant, SUM(is_sample) sample,
                                 MIN(published_at) first, MAX(published_at) last
                                 FROM mentions GROUP BY channel"""):
            print(dict(r))
        for r in conn.execute("SELECT * FROM ingest_runs ORDER BY id DESC LIMIT 10"):
            print(dict(r))


def import_teambhp(a) -> None:
    from pathlib import Path
    from .collectors import teambhp_import
    folders = [Path(f) for f in a.folders] or [d for d in teambhp_import.folders() if d.is_dir()]
    missing = [str(f) for f in folders if not f.is_dir()]
    if missing:
        raise SystemExit(f"not a folder: {', '.join(missing)}")
    since = f"{a.since}T00:00:00+00:00" if a.since else None
    with db.session() as conn:
        s = teambhp_import.run(conn, folders, since=since, dry_run=a.dry_run)
    print(f"{s['files']} pages ({s['unparsed']} without posts), {s['threads']} threads, {s['posts']} posts, "
          f"{s['quotes_removed']} quotes removed")
    print(f"about Mahindra: {s['items']}, {s['via_quote']} of them through the post they quote  "
          f"(skipped: {s['not_mahindra']} not about Mahindra, {s['empty']} empty, {s['older']} before --since)")
    print("dry run: nothing written" if a.dry_run else f"new mentions stored: {s['inserted']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voc")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--channels", default="youtube,reddit,news,teambhp")
    c.add_argument("--days", type=int, default=7)
    s = sub.add_parser("score")
    s.add_argument("--limit", type=int)
    s.add_argument("--offline", action="store_true", help="use the keyword scorer, no API key")
    r = sub.add_parser("run")
    r.add_argument("--channels", default="auto", help="comma list, or 'auto' = every channel with keys")
    r.add_argument("--days", type=int, default=None, help="default: days since the last successful run")
    r.add_argument("--offline", action="store_true")
    r.add_argument("--source", default="cli", help=argparse.SUPPRESS)
    sub.add_parser("stats")
    sub.add_parser("retag")
    ti = sub.add_parser("import-teambhp", help="load Team-BHP thread pages (markdown) into the channel")
    ti.add_argument("folders", nargs="*", help="folders of *.md pages (default: config/queries.yaml)")
    ti.add_argument("--since", help="only posts on or after this date (YYYY-MM-DD)")
    ti.add_argument("--dry-run", action="store_true", help="parse and count, write nothing")
    ti.add_argument("--no-score", action="store_true", help="store only; score later with `python -m voc score`")
    sd = sub.add_parser("seed-sample")
    sd.add_argument("--n", type=int, default=2500)
    sub.add_parser("purge-sample")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Hindi text on Windows consoles
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.cmd in ("collect", "score", "run", "retag") or (a.cmd == "import-teambhp" and not a.dry_run):
        # one ingestion at a time, whether started here or from the dashboard
        if not ingest.acquire(getattr(a, "source", "cli")):
            held = ingest.read_lock() or {}
            log.error("another ingestion is running (started %s from %s); try again when it finishes",
                      held.get("started_at"), held.get("source"))
            return 2
        try:
            if a.cmd == "retag":
                from .normalize import retag
                with db.session() as conn:
                    log.info("re-tagged %d mentions with the current catalog", retag(conn))
            elif a.cmd == "import-teambhp":
                import_teambhp(a)
                if not a.no_score:
                    score(None, False)
            elif a.cmd == "collect":
                collect(a.channels.split(","), a.days)
            elif a.cmd == "score":
                score(a.limit, a.offline)
            else:
                if a.channels == "auto":
                    channels = ingest.ready_channels()
                    for ch, r in ingest.channel_readiness().items():
                        if not r["ready"]:
                            log.info("skipping %s: %s", ch, r["reason"])
                else:
                    channels = a.channels.split(",")
                if a.days is None:
                    with db.session() as conn:
                        a.days = ingest.default_days(conn, channels)
                log.info("ingesting %s for the last %d day(s)", ", ".join(channels), a.days)
                collect(channels, a.days)
                score(None, a.offline)
        finally:
            ingest.release()
    elif a.cmd == "import-teambhp":  # --dry-run: no lock needed, nothing is written
        import_teambhp(a)
    elif a.cmd == "stats":
        stats()
    elif a.cmd == "seed-sample":
        with db.session() as conn:
            print(f"inserted {sample.seed(conn, a.n)} SAMPLE mentions (flagged is_sample=1)")
    elif a.cmd == "purge-sample":
        with db.session() as conn:
            print(f"removed {sample.purge(conn)} sample mentions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
