"""All numbers on both views come from here, from one filtered mention set, so
the Sentiment tree and Social Pulse always reconcile (BRD §9.3, acceptance 5).

Counting rules (stated in the UI, FR-29, FR-31, FR-32, §8.1):
  * Volume and share use UNIQUE mentions and OVERALL sentiment.
  * Reasons and the aspect table use ASPECT sentiment; one mention can feed
    several aspects, so aspect totals may exceed unique mentions.
  * Mentions below the confidence floor are listed but held out of share.
  * A model row = mentions tagged to the model or any of its variants.
  * The company row = every mention in scope, including brand-only mentions,
    counted once even when it names several models. So the company row is NOT
    the sum of its children.
  * Brand-only mentions appear only when Business unit = All.
  * Irrelevant mentions (scorer said not about Mahindra) are excluded.
"""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .config import (CHANNEL_VOICES, CHANNELS, LIVE_CHANNELS, SENTIMENTS, VOICES, aspects, catalog,
                     confidence_floor)

# ----------------------------------------------------------------- filters --


@dataclass
class Filters:
    bu: str = "all"
    channel: str = "all"
    voice: str = "all"           # all | public (owners, viewers) | press (publishers, creators)
    date_from: date | None = None
    date_to: date | None = None
    compare: str = "prev"        # none | prev | month | quarter | year | custom
    cmp_from: date | None = None
    cmp_to: date | None = None
    product: str | None = None   # product filter for Social Pulse


def _shift_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def compare_window(f: Filters) -> tuple[date, date] | None:
    """The comparison window, or None when one cannot be formed (FR-10)."""
    if f.compare == "none" or f.date_from is None or f.date_to is None:
        return None
    if f.compare == "custom":
        return (f.cmp_from, f.cmp_to) if f.cmp_from and f.cmp_to else None
    if f.compare == "prev":
        span = (f.date_to - f.date_from).days + 1
        return f.date_from - timedelta(days=span), f.date_from - timedelta(days=1)
    months = {"month": 1, "quarter": 3, "year": 12}.get(f.compare)
    if not months:
        return None
    return _shift_months(f.date_from, -months), _shift_months(f.date_to, -months)


# -------------------------------------------------------------- data load --


_COLS: str | None = None


def _columns(conn) -> str:
    """Every mention column except the full article body (up to 20 kB each):
    it is only read by the scorer, never by the dashboard."""
    global _COLS
    if _COLS is None:
        _COLS = ", ".join(f"m.{r[1]}" for r in conn.execute("PRAGMA table_info(mentions)") if r[1] != "body")
    return _COLS


def _load(conn, f: Filters, d_from: date | None, d_to: date | None) -> list[dict]:
    """Mentions in scope for channel, business unit and window, with their
    product tags and aspects attached."""
    where, params = ["m.relevant = 1"], []
    if f.channel != "all":
        where.append("m.channel = ?")
        params.append(f.channel)
    if f.voice in ("public", "press"):
        where.append("m.voice = ?")
        params.append(f.voice)
    if d_from:
        where.append("m.published_at >= ?")
        params.append(d_from.isoformat())
    if d_to:
        where.append("m.published_at < ?")
        params.append((d_to + timedelta(days=1)).isoformat())
    rows = [dict(r) for r in conn.execute(
        f"SELECT {_columns(conn)} FROM mentions m WHERE {' AND '.join(where)}", params)]
    if not rows:
        return []
    by_id = {r["id"]: r for r in rows}
    for r in rows:
        r["products"], r["aspects"] = set(), []
    ids = list(by_id)
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        q = ",".join("?" * len(chunk))
        for mid, pid in conn.execute(
                f"SELECT mention_id, product_id FROM mention_products WHERE mention_id IN ({q})", chunk):
            if pid in catalog().products:
                by_id[mid]["products"].add(pid)
        for mid, asp, sent, score in conn.execute(
                f"SELECT mention_id, aspect, sentiment, score FROM mention_aspects WHERE mention_id IN ({q})", chunk):
            by_id[mid]["aspects"].append({"aspect": asp, "sentiment": sent, "score": score})
    cat = catalog()
    if f.bu != "all":
        out = []
        for r in rows:
            keep = {p for p in r["products"] if cat.bu_of(p) == f.bu}
            if keep:
                r["products"] = keep
                out.append(r)
        rows = out
    return rows


def _in_node(r: dict, node: str) -> bool:
    if node == catalog().company_id:
        return True
    return bool(r["products"] & catalog().subtree(node))


# ------------------------------------------------------------- statistics --


def _shares(rows: list[dict]) -> dict:
    floor = confidence_floor()
    scored = [r for r in rows if (r["confidence"] or 0) >= floor]
    n = len(scored)
    c = Counter(r["overall_sentiment"] for r in scored)
    pct = (lambda k: round(100 * c[k] / n, 1)) if n else (lambda k: None)
    return {
        "mentions": len(rows), "in_share": n, "low_confidence": len(rows) - n,
        "counts": {s: c[s] for s in SENTIMENTS},
        "positive": pct("positive"), "negative": pct("negative"),
        "neutral": pct("neutral"), "mixed": pct("mixed"),
    }


def _reasons(rows: list[dict], sentiment: str, top: int | None = 3) -> list[dict]:
    """Aspects ranked by number of mentions holding that aspect sentiment."""
    labels = aspects()
    c = Counter()
    for r in rows:
        for a in {a["aspect"] for a in r["aspects"] if a["sentiment"] == sentiment}:
            c[a] += 1
    ranked = [{"aspect": k, "label": labels[k].label if k in labels else k, "count": v}
              for k, v in c.most_common() if v > 0]
    return ranked[:top] if top else ranked


def _move(cur, prev):
    if cur is None or prev is None:
        return None
    return round(cur - prev, 1)


def _node_stats(rows, cmp_rows, node: str) -> dict:
    mine = [r for r in rows if _in_node(r, node)]
    s = _shares(mine)
    out = {**s, "top_positive": _reasons(mine, "positive"), "top_negative": _reasons(mine, "negative")}
    if cmp_rows is None:
        out["positive_move"] = out["negative_move"] = None
    else:
        p = _shares([r for r in cmp_rows if _in_node(r, node)])
        out["positive_move"] = _move(s["positive"], p["positive"])
        out["negative_move"] = _move(s["negative"], p["negative"])
        out["compare_mentions"] = p["mentions"]
    return out


def tree(conn, f: Filters) -> dict:
    cat = catalog()
    rows = _load(conn, f, f.date_from, f.date_to)
    win = compare_window(f)
    cmp_rows = _load(conn, f, *win) if win else None

    def node(pid: str) -> dict:
        p = cat.products[pid]
        return {"id": pid, "name": p.name, "level": p.level, "business_unit": cat.bu_of(pid),
                **_node_stats(rows, cmp_rows, pid),
                "children": [node(c) for c in p.children]}

    models = [m for m in cat.models() if f.bu == "all" or m.business_unit == f.bu]
    root = {"id": cat.company_id, "name": cat.company_name, "level": "company",
            **_node_stats(rows, cmp_rows, cat.company_id),
            "brand_only": sum(1 for r in rows if not r["products"]),
            "children": [node(m.id) for m in models]}
    return {"root": root, "compare_window": [d.isoformat() for d in win] if win else None}


def node_card(conn, f: Filters, node_id: str) -> dict:
    cat = catalog()
    rows = [r for r in _load(conn, f, f.date_from, f.date_to) if _in_node(r, node_id)]
    win = compare_window(f)
    cmp_rows = _load(conn, f, *win) if win else None
    stats = _node_stats(rows, cmp_rows, node_id)
    if node_id == cat.company_id:
        name, kind = cat.company_name, "Company analysis"
    else:
        p = cat.products[node_id]
        name, kind = p.name, "Variant analysis" if p.parent else "Vehicle analysis"
    return {"id": node_id, "name": name, "type_label": kind, **stats,
            "strengths": _reasons(rows, "positive", top=8),
            "improve": _reasons(rows, "negative", top=8)}


def pulse(conn, f: Filters) -> dict:
    cat = catalog()
    rows = _load(conn, f, f.date_from, f.date_to)
    if f.product:
        rows = [r for r in rows if _in_node(r, f.product)]
    s = _shares(rows)
    floor = confidence_floor()
    in_share = [r for r in rows if (r["confidence"] or 0) >= floor]
    net = (s["counts"]["positive"] - s["counts"]["negative"]) / s["in_share"] if s["in_share"] else None
    confs = [r["confidence"] for r in rows if r["confidence"] is not None]

    # volume over time — every bucket kept on the axis (FR-21)
    first = min((r["published_at"][:10] for r in rows), default=None)
    lo = f.date_from or (date.fromisoformat(first) if first else None)
    hi = f.date_to or date.today()
    series = []
    if lo:
        monthly = (hi - lo).days > 120
        buckets: dict[str, Counter] = {}
        d = lo.replace(day=1) if monthly else lo
        while d <= hi:
            buckets[d.strftime("%Y-%m") if monthly else d.isoformat()] = Counter()
            d = _shift_months(d, 1) if monthly else d + timedelta(days=1)
        for r in rows:
            k = r["published_at"][:7] if monthly else r["published_at"][:10]
            if k in buckets:
                buckets[k][r["overall_sentiment"]] += 1
                buckets[k]["total"] += 1
        series = [{"bucket": k, **{x: v[x] for x in SENTIMENTS}, "total": v["total"]}
                  for k, v in buckets.items()]

    by_channel = defaultdict(Counter)
    for r in rows:
        by_channel[r["channel"]][r["overall_sentiment"]] += 1
    by_voice = defaultdict(Counter)
    for r in rows:
        by_voice[r.get("voice") or "public"][r["overall_sentiment"]] += 1
    by_product = Counter()
    for r in rows:
        tops = {_top_model(p) for p in r["products"]} or {None}
        for p in tops:
            by_product[p] += 1

    agg = defaultdict(lambda: {"mentions": 0, "score_sum": 0.0, **{x: 0 for x in SENTIMENTS}})
    for r in rows:
        for a in r["aspects"]:
            g = agg[a["aspect"]]
            g["mentions"] += 1
            g[a["sentiment"]] += 1
            g["score_sum"] += a["score"] or 0
    labels = aspects()
    aspect_table = sorted(({
        "aspect": k, "label": labels[k].label if k in labels else k,
        "family": labels[k].family if k in labels else "",
        "mentions": v["mentions"], **{x: v[x] for x in SENTIMENTS},
        "avg_score": round(v["score_sum"] / v["mentions"], 2)} for k, v in agg.items()),
        key=lambda x: -x["mentions"])

    pos = [r for r in in_share if r["overall_sentiment"] == "positive"]
    neg = [r for r in in_share if r["overall_sentiment"] == "negative"]
    # strongest = highest score; ties go to the surer reading, then the more liked
    # (Team-BHP: thanked) post, then the one covering more aspects
    rank = lambda r: (r["confidence"] or 0, r["likes"] or 0, len(r["aspects"]))
    best = max(pos, key=lambda r: (r["overall_score"] or 0, *rank(r)), default=None)
    worst = min(neg, key=lambda r: (r["overall_score"] or 0, *(-x for x in rank(r))), default=None)

    return {
        "kpis": {"mentions": s["mentions"], "pulse": round(50 + 50 * net) if net is not None else None,
                 "positive": s["positive"], "negative": s["negative"],
                 "neutral": s["neutral"], "mixed": s["mixed"],
                 "low_confidence": s["low_confidence"],
                 "avg_confidence": round(sum(confs) / len(confs), 2) if confs else None,
                 "aspect_mentions": sum(len(r["aspects"]) for r in rows)},
        "sentiment_mix": s["counts"],
        "volume": series, "bucket": "month" if series and len(series[0]["bucket"]) == 7 else "day",
        "by_channel": [{"channel": c, "label": dict(CHANNELS).get(c, c), "total": sum(v.values()),
                        **{x: v[x] for x in SENTIMENTS}}
                       for c, v in sorted(by_channel.items(), key=lambda kv: -sum(kv[1].values()))],
        "by_voice": [{"voice": v, "label": dict(VOICES).get(v, v), "total": sum(c.values()),
                      **{x: c[x] for x in SENTIMENTS}} for v, c in sorted(by_voice.items())],
        "by_product": [{"id": p, "name": cat.products[p].name if p else "Mahindra (brand only)", "total": n}
                       for p, n in by_product.most_common()],
        "aspects": aspect_table,
        "strongest_positive": _mention_out(best),
        "loudest_negative": _mention_out(worst),
    }


def _top_model(pid: str) -> str:
    p = catalog().products[pid]
    while p.parent:
        p = catalog().products[p.parent]
    return p.id


def _mention_out(r: dict | None) -> dict | None:
    if not r:
        return None
    cat, labels = catalog(), aspects()
    return {
        "id": r["id"], "channel": r["channel"], "channel_label": dict(CHANNELS).get(r["channel"], r["channel"]),
        "kind": r["kind"], "url": r["url"], "author": r["author"], "title": r["title"],
        "context": r["context"], "text": r["text"], "lang": r["lang"], "likes": r["likes"],
        "published_at": r["published_at"], "undated": bool(r["undated"]),
        "sentiment": r["overall_sentiment"], "score": r["overall_score"],
        "confidence": r["confidence"], "low_confidence": (r["confidence"] or 0) < confidence_floor(),
        "is_sample": bool(r["is_sample"]), "voice": r.get("voice"),
        # how much the scorer read: the whole article / post, or only its headline
        "read": ("full" if r.get("body_status") in ("feed", "fetched")
                 else "headline" if r["channel"] == "news" else None),
        "products": [cat.products[p].name for p in sorted(r["products"])] or ["Mahindra"],
        "aspects": [{"aspect": a["aspect"], "label": labels[a["aspect"]].label if a["aspect"] in labels else a["aspect"],
                     "sentiment": a["sentiment"], "score": a["score"]} for a in r["aspects"]],
    }


def mentions(conn, f: Filters, node: str | None = None, sentiment: str | None = None,
             aspect: str | None = None, aspect_sentiment: str | None = None,
             q: str | None = None, page: int = 1, size: int = 25) -> dict:
    """Evidence set / feed (FR-27, FR-28, FR-30): same filters plus the cut."""
    rows = _load(conn, f, f.date_from, f.date_to)
    if f.product:
        rows = [r for r in rows if _in_node(r, f.product)]
    if node:
        rows = [r for r in rows if _in_node(r, node)]
    if sentiment:
        floor = confidence_floor()
        rows = [r for r in rows if r["overall_sentiment"] == sentiment and (r["confidence"] or 0) >= floor]
    if aspect:
        rows = [r for r in rows if any(a["aspect"] == aspect and
                                       (not aspect_sentiment or a["sentiment"] == aspect_sentiment)
                                       for a in r["aspects"])]
    total_before_search = len(rows)
    if q:
        ql = q.lower()
        cat = catalog()
        rows = [r for r in rows if ql in " ".join(str(x or "") for x in (
            r["text"], r["title"], r["author"], r["context"],
            *(cat.products[p].name for p in r["products"]))).lower()]
    rows.sort(key=lambda r: r["published_at"] or "", reverse=True)
    start = (page - 1) * size
    return {"total": len(rows), "total_before_search": total_before_search, "page": page, "size": size,
            "items": [_mention_out(r) for r in rows[start:start + size]]}


def meta(conn) -> dict:
    cat = catalog()
    last = {r["channel"]: dict(r) for r in conn.execute(
        """SELECT channel, MAX(finished_at) AS finished_at FROM ingest_runs
           WHERE status='ok' GROUP BY channel""")}
    span = conn.execute("SELECT MIN(published_at), MAX(published_at), COUNT(*), SUM(is_sample) FROM mentions").fetchone()
    return {
        "company": {"id": cat.company_id, "name": cat.company_name},
        "business_units": [{"id": "all", "name": "All"}] + cat.business_units,
        "channels": [{"id": "all", "name": "All channels", "live": True}] +
                    [{"id": c, "name": n, "live": c in LIVE_CHANNELS,
                      "voices": CHANNEL_VOICES.get(c, ["public"])} for c, n in CHANNELS],
        "voices": [{"id": "all", "name": "All voices"}] + [{"id": v, "name": n} for v, n in VOICES],
        "products": [{"id": p.id, "name": p.name, "parent": p.parent, "business_unit": cat.bu_of(p.id)}
                     for p in cat.products.values()],
        "last_ingest": last,
        "corpus": {"from": span[0], "to": span[1], "mentions": span[2], "sample": span[3] or 0},
        "confidence_floor": confidence_floor(),
        "today": datetime.now(timezone.utc).date().isoformat(),
    }


def coverage(conn) -> list[dict]:
    """Admin coverage (FR-40): in / scored / low-confidence by channel and day."""
    floor = confidence_floor()
    return [dict(r) for r in conn.execute(
        """SELECT channel, substr(published_at,1,10) AS day, COUNT(*) AS mentions_in,
                  SUM(relevant IS NOT NULL) AS scored, SUM(relevant = 0) AS irrelevant,
                  SUM(relevant = 1 AND confidence < ?) AS low_confidence
           FROM mentions GROUP BY channel, day ORDER BY day DESC, channel LIMIT 500""", (floor,))]
