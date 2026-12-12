"""Polite full-text fetcher for news articles.

Rules it always follows:
  * robots.txt is read (with our own User-Agent) and obeyed, wildcards included;
    Crawl-delay is honoured.
  * At most one request at a time per site, at least MIN_DELAY seconds apart;
    different sites are fetched in parallel.
  * A bot-protection page (Cloudflare "Just a moment…", CAPTCHA) is recorded as
    'blocked' and the site is skipped for the rest of the run — never bypassed.
  * Google News links are not fetched (they only redirect through Google).
  * The full text is kept for sentiment scoring; the dashboard shows only an
    excerpt and links to the publisher.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; mahindra-voc/0.2; internal customer-research tool)"
MIN_DELAY = 1.5          # seconds between requests to the same site
MAX_BYTES = 3_000_000
MAX_BODY = 20_000        # characters stored per article
MIN_BODY = 300           # shorter than this = paywall teaser / extraction failure
WORKERS = 6
BOT_WALL = re.compile(r"Just a moment\.\.\.|cf-chl|challenge-platform|captcha|Attention Required", re.I)


# ------------------------------------------------------------------ robots --

class Robots:
    """Minimal robots.txt matcher with Google-style wildcards (* and $) and
    longest-match precedence. Python's urllib.robotparser is not used: it
    ignores wildcards and treats a 403 on robots.txt as 'disallow everything'
    even when the 403 is only a bot filter on that one file."""

    def __init__(self, text: str | None, agent: str):
        self.rules: list[tuple[bool, str]] = []
        self.delay: float | None = None
        if text is None:
            return
        groups, cur, in_rules = [], None, False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (s.strip() for s in line.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if cur is None or in_rules:
                    cur = {"agents": [], "rules": [], "delay": None}
                    groups.append(cur)
                    in_rules = False
                cur["agents"].append(v.lower())
            elif cur is not None and k in ("allow", "disallow"):
                in_rules = True
                if v:
                    cur["rules"].append((k == "allow", v))
            elif cur is not None and k == "crawl-delay":
                in_rules = True
                try:
                    cur["delay"] = float(v)
                except ValueError:
                    pass
        token = agent.lower()
        mine = [g for g in groups if any(a != "*" and a in token for a in g["agents"])]
        chosen = mine or [g for g in groups if "*" in g["agents"]]
        for g in chosen:
            self.rules += g["rules"]
            self.delay = g["delay"] if g["delay"] is not None else self.delay

    @staticmethod
    def _rx(pattern: str) -> re.Pattern:
        anchored = pattern.endswith("$")
        body = re.escape(pattern.rstrip("$")).replace(r"\*", ".*")
        return re.compile("^" + body + ("$" if anchored else ""))

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        best, verdict = -1, True
        for allow, pat in self.rules:
            if self._rx(pat).match(path):
                n = len(pat)  # longest matching rule wins; on a tie, Allow wins
                if n > best or (n == best and allow):
                    best, verdict = n, allow
        return verdict


# ----------------------------------------------------------------- fetcher --

class Fetcher:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9,hi;q=0.8"})
        self._robots: dict[str, Robots | None] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._blocked: set[str] = set()
        self._guard = threading.Lock()

    def _host_lock(self, host: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(host, threading.Lock())

    def _robots_for(self, origin: str) -> Robots | None:
        """None = robots.txt unreadable because of a bot wall: treat site as off-limits."""
        if origin not in self._robots:
            try:
                r = self.s.get(origin + "/robots.txt", timeout=15)
                if r.status_code in (404, 410):
                    self._robots[origin] = Robots("", USER_AGENT)
                elif r.ok and not BOT_WALL.search(r.text[:2000]):
                    self._robots[origin] = Robots(r.text, USER_AGENT)
                else:
                    self._robots[origin] = None
            except requests.RequestException:
                self._robots[origin] = None
        return self._robots[origin]

    def fetch(self, url: str) -> tuple[str | None, str]:
        """(article text or None, status)."""
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc:
            return None, "error"
        if p.netloc.endswith("news.google.com"):
            return None, "google-news"
        origin = f"{p.scheme}://{p.netloc}"
        with self._host_lock(p.netloc):
            if p.netloc in self._blocked:
                return None, "blocked"
            robots = self._robots_for(origin)
            if robots is None:
                self._blocked.add(p.netloc)
                return None, "blocked"
            if not robots.allowed(url):
                return None, "robots"
            wait = max(MIN_DELAY, robots.delay or 0) - (time.monotonic() - self._last.get(p.netloc, 0))
            if wait > 0:
                time.sleep(min(wait, 30))
            try:
                r = self.s.get(url, timeout=20, stream=True)
                raw = r.raw.read(MAX_BYTES, decode_content=True)
            except requests.RequestException as e:
                log.debug("fetch %s: %s", url, e)
                return None, "error"
            finally:
                self._last[p.netloc] = time.monotonic()
            html = raw.decode(r.encoding or "utf-8", errors="replace")
            if r.status_code in (403, 429, 503) or BOT_WALL.search(html[:5000]):
                self._blocked.add(p.netloc)
                log.info("bot protection or refusal at %s (%s); skipping site this run", p.netloc, r.status_code)
                return None, "blocked"
            if r.status_code >= 400:
                return None, "error"
        text = extract(html, url)
        if not text or len(text) < MIN_BODY:
            return None, "too-short"
        return text[:MAX_BODY], "fetched"

    def fetch_many(self, urls: list[str]) -> dict[str, tuple[str | None, str]]:
        with ThreadPoolExecutor(WORKERS) as ex:
            return dict(zip(urls, ex.map(self.fetch, urls)))


def extract(html: str, url: str | None = None) -> str | None:
    import trafilatura
    return trafilatura.extract(html, url=url, favor_precision=True, include_comments=False,
                               include_tables=False, deduplicate=True)
