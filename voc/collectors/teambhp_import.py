"""Team-BHP channel: posts from the team-bhp.com forum, about Mahindra only.

Nothing here makes web requests; the channel is filled from files on disk: thread
pages saved before Team-BHP's written permission of 2026-12-11 (Firecrawl
markdown), which covers using that data for this project's analysis (credit
Team-BHP as the source, no redistribution), and the exports Team-BHP sends from
now on in the same layout.

The dashboard's Refresh button (`python -m voc run`) reads every *.md file in the
Team-BHP folders (config/queries.yaml, teambhp.folders; subfolders included)
when a file there was added or changed since the last read, and skips them
otherwise. `python -m voc import-teambhp <folders>` loads any folder by hand.

Each post becomes one mention: the first post of a thread is a "thread" mention
(native id = thread id), every other post a "reply" (native id =
"{thread id}-{post id}", URL = page URL + "#post{id}"). A post is kept when it
names Mahindra or a catalog model, sits in a thread whose title does, or quotes a
post that does; in that last case the quoted lines become its context, so the
scorer can tell what it is answering (and tagging can count it for that model).

Page layout (vBulletin 3 rendered to markdown) per post:
    ![Old](.../post_old.gif "Old") 22nd October 2025, 16:07 <br><br>#[**1**](URL#post6045022 "permalink")
    [author](https://www.team-bhp.com/forum/members/...)  rank / location / Posts / Thanked lines
    body, with quotes as "Quote:" + "Originally Posted by **X** [View Post](URL#postN)" + quoted text
    status icon line, "(N) Thanks", "The following N BHPians Thank ..."
Rows are table cells joined by <br> on simple posts and plain lines on posts
with quotes; both are normalised to lines first.

Quotes are removed so each post is scored on its own words: quoted paragraphs
are matched against the quoted post's text (looked up by post id across every
imported page); when that post isn't on disk, only the first paragraph after
"Originally Posted by" is dropped.
"""
from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..articles import MAX_BODY
from ..config import ROOT, queries
from ..normalize import now_iso, store, tag_products

log = logging.getLogger(__name__)
CHANNEL = "teambhp"
FILES_KEY = "file://teambhp"  # http_cache row: fingerprint of the files the last read saw
BASE = "https://www.team-bhp.com"
IST = timezone(timedelta(hours=5, minutes=30))  # Team-BHP shows Indian time
EXCERPT = 600
QUOTE_CONTEXT = 600  # characters of quoted text kept as a reply's context

# thread URL, also as a page-N URL's base or a "-post123" link to the page holding that post
_THREAD_URL = re.compile(r"^https?://www\.team-bhp\.com/forum/([\w-]+)/(\d+)-([\w-]+?)"
                         r"(?:-new-post|-last-post|-post\d+)?\.html$")
_DATE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4}),?\s+(\d{1,2}):(\d{2})")
_REL_DATE = re.compile(r"\b(Today|Yesterday),?\s+(\d{1,2}):(\d{2})", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}

_SOURCE = re.compile(r"^# Source:\s*(\S+)", re.M)
_HEADER = re.compile(
    r'statusicon/post_\w+\.gif "[^"]*"\)\s*(?P<date>[^<\n|#]*?)\s*(?:<br>|\\|\s)*'
    r'#\[\*\*(?P<n>\d+)\*\*\]\((?P<purl>[^)\s]+?)#post(?P<pid>\d+) "permalink"\)')
_PAGE = re.compile(r"Page\s+(\d+)\s*(?:<br>)?\s*of\s+(\d+)", re.I)
_AUTHOR = re.compile(r"\[([^\]]+)\]\(https://www\.team-bhp\.com/forum/members/[^)\s]+\)")
_INFO_END = (re.compile(r"^Thanked:\s*(?:[\d,]+\s+Times?|Once|Twice)$", re.I), re.compile(r"^Posts:\s*[\d,]+$", re.I))
_INFO = re.compile(r"^(Infractions|Join Date|Location|Posts|Thanked|Rep Power|Blog Entries):", re.I)
# the same profile lines when they share the body's first paragraph: "Infractions: 0/1 (5) text…"
_INFO_PREFIX = re.compile(r"^(?:(?:Infractions:\s*\d+/\d+\s*\(\d+\)|Thanked:\s*(?:[\d,]+\s+Times?|Once|Twice))"
                          r"\s*(?:\|\\?\s*)?)+", re.I)
_BODY_END = re.compile(r"statusicon/user_|^\(\d+\)\s*Thanks$|^The following \d+ BHPians? Thanks?|"
                       r"^(Similar Threads|Thread Tools|Quick Reply|« Previous Thread)", re.I)
_THANKS = (re.compile(r"^\(([\d,]+)\)\s*Thanks?$", re.I),                    # "(12) Thanks"
           re.compile(r"^The following ([\d,]+) BHPians? Thanks?\b", re.I))   # "The following 12 BHPians Thank …"
_SENT_BREAK = re.compile(r"[.!?]\s+|\n+")
_EDITED = re.compile(r"^_?Last edited by .*$", re.I)
_QUOTE = re.compile(r"^Quote:\s*$")
_IMG = re.compile(r"\[?!\[[^\]]*\]\([^)]*\)(?:\]\([^)]*\))?")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_ESC = re.compile(r"\\([_*#\[\]|\-`>+.!()])")
_NOISE = re.compile(r"^(Attached Thumbnails|Attached Images|Attached Files|Click to enlarge\.?|View My Garage|\* \* \*)$", re.I)
_RE_TITLE = re.compile(r"^re:\s*(.+)$", re.I)
_ACRONYMS = {"amt", "at", "mt", "dct", "cvt", "ev", "evs", "suv", "suvs", "muv", "cng", "bhp", "ncap", "adas",
             "4x4", "4wd", "awd", "xuv", "xev", "tuv", "kuv", "be", "ac", "abs", "ota", "rto", "ltr", "ltrs",
             "mg", "bmw", "byd", "vw", "kia", "km", "kms", "ice", "phev", "hev", "fy", "lwb"}


def canonical(url: str) -> tuple[str, str, str] | None:
    """(section, thread id, page-1 URL) for a Team-BHP thread URL."""
    url = url.split("#")[0].split("?")[0]
    m = _THREAD_URL.match(url)
    if not m:
        return None
    section, tid, slug = m.groups()
    return section, tid, f"{BASE}/forum/{section}/{tid}-{slug}.html"


def _parse_date(text: str, fetched: datetime) -> str | None:
    """Post date shown in Indian time ("22nd October 2025, 16:07", "Today, 09:15") -> ISO UTC."""
    m = _DATE.search(text)
    if m:
        d, mon, y, hh, mm = m.groups()
        month = _MONTHS.get(mon.lower())
        if month:
            local = datetime(int(y), month, int(d), int(hh), int(mm), tzinfo=IST)
            return local.astimezone(timezone.utc).isoformat()
    m = _REL_DATE.search(text)
    if m:
        day = fetched.astimezone(IST).date() - timedelta(days=1 if m.group(1).lower() == "yesterday" else 0)
        local = datetime(day.year, day.month, day.day, int(m.group(2)), int(m.group(3)), tzinfo=IST)
        return local.astimezone(timezone.utc).isoformat()
    return None


def _excerpt(text: str) -> str:
    """What the dashboard shows: the post's opening, unless the opening never names
    Mahindra or a model; then from the first sentence that does (marked with "…")."""
    if not any(tag_products(text[:EXCERPT])):
        starts = [0] + [m.end() for m in _SENT_BREAK.finditer(text)]
        for a, b in zip(starts, starts[1:] + [len(text)]):
            if any(tag_products(text[a:b])):
                if a:
                    text = "…" + text[a:]
                break
    return text if len(text) <= EXCERPT else text[:EXCERPT].rsplit(" ", 1)[0] + "…"


def _item(t: dict, post: dict, url: str) -> dict:
    text = post["text"]
    first = post["position"] == 1
    return {
        "native_id": t["thread_id"] if first else f"{t['thread_id']}-{post['post_id']}",
        "kind": "thread" if first else "reply",
        "url": t["url"] if first else f"{url}#post{post['post_id']}",
        "author": post["author"], "title": t["title"], "context": t["section"].replace("-", " ").title(),
        "text": _excerpt(text), "body": text[:MAX_BODY], "body_status": "fetched",
        "likes": post.get("thanks", 0),  # Team-BHP's "Thanks", its equivalent of a like
        "published_at": post["published_at"], "voice": "public",
    }


def _lines(segment: str) -> list[str]:
    """Table cells and plain lines -> plain lines (<br> = line break)."""
    out = []
    for raw in segment.replace("<br>", "\n").splitlines():
        s = raw.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|") and not s.endswith("\\|"):
            s = s[:-1]
        s = s.strip()
        if re.fullmatch(r"(-{3}\s*\|?\s*)+", s):
            continue
        out.append(s)
    return out


def _drop_mod_notes(lines: list[str]) -> list[str]:
    """Remove moderators' notes inserted into a post (bold "**Moderator Note: …**",
    possibly over several lines): they are not the author's words."""
    out, i = [], 0
    while i < len(lines):
        first = lines[i].strip()
        if first.startswith("**Moderator Note"):
            if first.endswith("**"):  # one-line note
                end = i
            else:  # up to the line that closes the bold; if none nearby, drop just this line
                end = next((j for j in range(i + 1, min(i + 12, len(lines))) if lines[j].strip().endswith("**")), i)
            i = end + 1
            continue
        out.append(lines[i])
        i += 1
    return out


def _clean(line: str) -> str:
    line = _IMG.sub("", line)
    line = _LINK.sub(r"\1", line)
    line = line.replace("**", "")
    line = re.sub(r"^#{1,6}\s+", "", line.strip())
    line = _ESC.sub(r"\1", line)
    return re.sub(r"\s+", " ", line).strip()


def _paragraphs(lines: list[str]) -> list[str]:
    paras, cur = [], []
    for ln in lines:
        if ln:
            cur.append(ln)
        elif cur:
            paras.append(" ".join(cur)); cur = []
    if cur:
        paras.append(" ".join(cur))
    return paras


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def title_from_slug(slug: str) -> str:
    words = slug.split("-")
    out = []
    for i, w in enumerate(words):
        if w in _ACRONYMS or re.fullmatch(r"[a-z]*\d+[a-z\d]*", w) and len(w) <= 6:
            out.append(w.upper())
        else:
            out.append(w.capitalize() if i == 0 else w)
    return " ".join(out)


def parse_page(text: str, fetched: datetime) -> dict | None:
    """One saved page -> thread info + posts (text still contains quotes; see split_quotes)."""
    m = _SOURCE.search(text)
    if not m:
        return None
    url = m.group(1).split("#")[0]
    pm = _PAGE.search(text)
    page = int(pm.group(1)) if pm else 1
    base_url = url[: -len(f"-{page}.html")] + ".html" if page > 1 and url.endswith(f"-{page}.html") else url
    c = canonical(base_url)
    if not c:
        return None
    section, tid, base = c
    slug = base.rsplit("/", 1)[1][len(tid) + 1:-5]
    headers = list(_HEADER.finditer(text))
    posts = []
    for i, h in enumerate(headers):
        seg = text[h.end(): headers[i + 1].start() if i + 1 < len(headers) else len(text)]
        lines = _lines(seg)
        am = _AUTHOR.search(seg)
        author = _ESC.sub(r"\1", am.group(1)) if am else None
        start = 0
        for rx in _INFO_END:  # body starts after "Thanked: N Times", else after "Posts: N"
            hit = next((j for j, ln in enumerate(lines[:25]) if rx.match(_clean(ln))), None)
            if hit is not None:
                start = hit + 1
                break
        while start < len(lines) and _INFO.match(_clean(lines[start])):  # e.g. "Infractions: 0/1 (5)"
            start += 1
        body, end = [], len(lines)
        for j in range(start, len(lines)):
            if _BODY_END.search(lines[j]):
                end = j
                break
            body.append(lines[j])
        thanks = 0
        for ln in lines[end:]:
            m = next((m for m in (rx.match(_clean(ln)) for rx in _THANKS) if m), None)
            if m:
                thanks = int(m.group(1).replace(",", ""))
                break
        posts.append({
            "post_id": h.group("pid"), "position": int(h.group("n")), "author": author,
            "published_at": _parse_date(h.group("date"), fetched), "lines": _drop_mod_notes(body), "thanks": thanks,
        })
    return {"thread_id": tid, "url": base, "page_url": url, "page": page, "section": section,
            "title": title_from_slug(slug), "posts": posts}


def split_quotes(lines: list[str], known: dict[str, str]) -> tuple[str, list[tuple[str | None, str]]]:
    """Post lines -> (own words, quotes removed as (quoted post id or None, quoted text))."""
    paras = _paragraphs(lines)  # raw paragraphs: the post id in "View Post" links is still there
    out: list[str] = []
    quoted: list[tuple[str | None, str]] = []
    i = 0
    while i < len(paras):
        text = _clean(paras[i])
        if not _QUOTE.match(text):
            if text and not (_EDITED.match(text) or _NOISE.match(text)):
                out.append(text)
            i += 1
            continue
        i += 1
        sid = source = None
        if i < len(paras) and _clean(paras[i]).lower().startswith("originally posted by"):
            m = re.search(r"#post(\d+)", paras[i])
            sid = m.group(1) if m else None
            source = known.get(sid) if sid else None
            i += 1
        start = i
        if source:  # quoted paragraphs are the ones found in the quoted post
            src = _norm(source)
            while i < len(paras):
                q = _norm(_clean(paras[i]))
                if not q or q not in src or _QUOTE.match(_clean(paras[i])):
                    break
                i += 1
        elif i < len(paras):  # quoted post not on disk: drop one paragraph
            i += 1
        quoted.append((sid, " ".join(t for t in (_clean(x) for x in paras[start:i]) if t)))
    return "\n\n".join(out), quoted


def _raw_text(lines: list[str]) -> str:
    return " ".join(_clean(x) for x in lines if _clean(x))


def page_files(folders: list[Path]) -> list[Path]:
    """Every *.md file in the folders and their subfolders, each once."""
    out, seen = [], set()
    for folder in folders:
        for f in sorted(Path(folder).rglob("*.md")):
            if f.resolve() not in seen:
                seen.add(f.resolve())
                out.append(f)
    return out


def load(folders: list[Path]) -> tuple[list[dict], dict]:
    """Parse every page in the folders; one entry per unique post. A page saved more
    than once (in two deliveries, say) is read from the copy with the most posts."""
    best: dict[tuple[str, int], dict] = {}
    stats = {"files": 0, "unparsed": 0}
    per_dir, unread = Counter(), Counter()
    files = page_files(folders)
    with ThreadPoolExecutor(8) as pool:  # reads overlap: cold disks and virus scans are slow per file
        texts = pool.map(lambda f: f.read_text(encoding="utf-8", errors="replace"), files)
        for f, text in zip(files, texts):
            stats["files"] += 1
            per_dir[f.parent] += 1
            p = parse_page(text, datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc))
            if not p or not p["posts"]:
                stats["unparsed"] += 1
                unread[f.parent] += 1
                continue
            key = (p["thread_id"], p["page"])
            if key not in best or len(p["posts"]) > len(best[key]["posts"]):
                best[key] = p
    for d, n in unread.items():  # a delivery in another layout shows up here, not as silence
        if n >= 10 and n > per_dir[d] / 2:
            log.error("%d of %d pages in %s have no posts the importer can read; "
                      "their layout may differ from the saved pages", n, per_dir[d], d)
    pages = list(best.values())
    known = {post["post_id"]: _raw_text(post["lines"]) for p in pages for post in p["posts"]}
    posts, seen = [], set()
    titles: dict[str, Counter] = defaultdict(Counter)
    for p in pages:
        for post in p["posts"]:
            if post["post_id"] in seen:
                continue
            seen.add(post["post_id"])
            text, quoted = split_quotes(post["lines"], known)
            paras = [x for x in (_INFO_PREFIX.sub("", x, count=1) if k == 0 else x
                                 for k, x in enumerate(text.split("\n\n") if text else [])) if x]
            for k in range(min(2, len(paras))):  # vBulletin post title = "Re: <thread title>"
                m = _RE_TITLE.match(paras[k])
                if m:
                    titles[p["thread_id"]][m.group(1).strip()] += 1
                    paras.pop(k)
                    break
            posts.append({**post, "text": "\n\n".join(paras), "quoted": quoted, "thread": p})
    for p in pages:  # the real thread title where a reply carries it; the URL's wording otherwise
        cands = titles.get(p["thread_id"])
        if cands:  # merged threads carry several; take the one closest to the URL's wording
            slug = set(_norm(p["url"].rsplit("/", 1)[1][:-5]).split())
            p["title"] = max(cands, key=lambda t: (len(slug & set(_norm(t).split())), cands[t]))
    stats["posts"] = len(posts)
    stats["threads"] = len({p["thread_id"] for p in pages})
    return posts, stats


_NAMES: dict[str, bool] = {}  # per to_items() run: thread titles and much-quoted posts recur


def _names_mahindra(text: str) -> bool:
    """Does the text name Mahindra or a catalog model?"""
    if text not in _NAMES:
        _NAMES[text] = any(tag_products(text))
    return _NAMES[text]


def _quoted_mahindra(post: dict, own: dict[str, str]) -> str | None:
    """Context for a post that doesn't name Mahindra itself: the lines it quotes,
    when they or the quoted post name Mahindra or a model. None otherwise."""
    for sid, passage in post["quoted"]:
        source = own.get(sid, "") if sid else ""
        if _names_mahindra(passage) or (source and _names_mahindra(source)):
            return f"Quoted post: {passage or source}"[:QUOTE_CONTEXT]
    return None


def to_items(posts: list[dict], since: str | None = None) -> tuple[list[dict], dict]:
    """Posts -> mention items: Mahindra-related posts only (see the module docstring),
    optionally only posts since a date."""
    items, skipped = [], {"empty": 0, "undated": 0, "older": 0, "not_mahindra": 0, "via_quote": 0}
    own = {p["post_id"]: p["text"] for p in posts}
    _NAMES.clear()  # a catalog change between runs must count
    for post in posts:
        t = post["thread"]
        if len(post["text"]) < 2:
            skipped["empty"] += 1
            continue
        if not post["published_at"]:
            skipped["undated"] += 1
            continue
        if since and post["published_at"] < since:
            skipped["older"] += 1
            continue
        context = None
        if not (_names_mahindra(post["text"]) or _names_mahindra(t["title"])):
            context = _quoted_mahindra(post, own)
            if not context:
                skipped["not_mahindra"] += 1
                continue
            skipped["via_quote"] += 1
        item = _item(t, post, t["page_url"])  # only now: its excerpt is the costly part
        if context:
            item["context"] = context
        items.append(item)
    _NAMES.clear()
    return items, skipped


def folders() -> list[Path]:
    """Where Team-BHP's files are kept (config/queries.yaml, teambhp.folders)."""
    return [ROOT / f for f in (queries().get("teambhp") or {}).get("folders") or ["data/teambhp"]]


def has_files() -> bool:
    return any(next(d.rglob("*.md"), None) for d in folders() if d.is_dir())


def _fingerprint(paths: list[Path]) -> str:
    """Changes when a file is added, removed or rewritten, or this importer changes."""
    h = hashlib.sha1(Path(__file__).read_bytes())
    for f in paths:
        st = f.stat()
        h.update(f"{f}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def collect(days: int, conn=None) -> list[dict]:
    """For the Refresh button: Mahindra posts from every file in the Team-BHP folders,
    or nothing when no file was added or changed since the last read. `days` doesn't
    apply (the files decide); posts already stored are skipped by store()."""
    dirs = [d for d in folders() if d.is_dir()]
    paths = page_files(dirs)
    fp = _fingerprint(paths)
    if conn is not None:
        row = conn.execute("SELECT etag FROM http_cache WHERE url=?", (FILES_KEY,)).fetchone()
        if row and row[0] == fp:
            log.info("no new or changed Team-BHP files since the last read")
            return []
    log.info("reading %d Team-BHP pages", len(paths))
    posts, stats = load(dirs)
    items, skipped = to_items(posts)
    log.info("teambhp files: %s", {**stats, **skipped, "items": len(items)})
    if conn is not None:  # written with the posts: a failed store rolls it back
        conn.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?)", (FILES_KEY, fp, None, now_iso()))
    return items


def run(conn, folders: list[Path], since: str | None = None, dry_run: bool = False) -> dict:
    posts, stats = load(folders)
    items, skipped = to_items(posts, since)
    stats.update(skipped)
    stats["items"] = len(items)
    stats["quotes_removed"] = sum(len(p["quoted"]) for p in posts)
    if not dry_run:
        stats["inserted"] = store(conn, items, CHANNEL)
        conn.commit()
    log.info("teambhp import: %s", stats)
    return stats

