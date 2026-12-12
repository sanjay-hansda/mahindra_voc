"""Aspect-level sentiment scoring (BRD §8.4, FR-31, FR-32).

Scorers (pick with VOC_SCORER=gemini|claude|lexicon; default: the first
whose key is set, in that order):
  * GeminiScorer  — batches of mentions to the Gemini API (REST) with a JSON
                    response schema. Needs GEMINI_API_KEY.
  * ClaudeScorer  — same prompt and schema on the Claude API. Needs
                    ANTHROPIC_API_KEY.
  * LexiconScorer — offline keyword fallback so the pipeline runs without a
                    key. Lower quality; confidence is capped so it is visible.
"""
from __future__ import annotations

import json
import logging
import re
import time

import requests

from .config import SENTIMENTS, aspects, catalog, env
from .normalize import now_iso

log = logging.getLogger(__name__)
BATCH = 20


def pending(conn, limit: int | None = None) -> list[dict]:
    sql = """SELECT m.id, m.channel, m.title, m.context, m.text, m.body, m.lang,
                    GROUP_CONCAT(mp.product_id) AS products
             FROM mentions m LEFT JOIN mention_products mp ON mp.mention_id = m.id
             WHERE m.relevant IS NULL GROUP BY m.id ORDER BY m.published_at DESC"""
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in conn.execute(sql)]


def save(conn, mid: str, result: dict, scorer: str) -> None:
    conn.execute("DELETE FROM mention_aspects WHERE mention_id=?", (mid,))
    conn.execute(
        """UPDATE mentions SET relevant=?, overall_sentiment=?, overall_score=?,
           confidence=?, scored_by=?, scored_at=? WHERE id=?""",
        (1 if result["relevant"] else 0, result["overall_sentiment"],
         _clamp(result["overall_score"], -1, 1), _clamp(result["confidence"], 0, 1),
         scorer, now_iso(), mid))
    valid = aspects()
    for a in result.get("aspects", []):
        if a["aspect"] in valid and a["sentiment"] in SENTIMENTS:
            conn.execute("INSERT OR REPLACE INTO mention_aspects VALUES (?,?,?,?)",
                         (mid, a["aspect"], a["sentiment"], _clamp(a.get("score", 0), -1, 1)))


def _clamp(v, lo, hi):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return 0.0


def run(conn, limit: int | None = None, force_offline: bool = False) -> tuple[int, str]:
    rows = pending(conn, limit)
    if not rows:
        return 0, "none"
    from concurrent.futures import ThreadPoolExecutor, as_completed
    scorer = LexiconScorer() if force_offline else make_scorer()
    if hasattr(scorer, "_headers"):
        scorer._headers()  # fetch the access token once before the threads start
    workers = 1 if isinstance(scorer, LexiconScorer) else int(env("VOC_SCORE_WORKERS", "6"))
    batches = [rows[i:i + BATCH] for i in range(0, len(rows), BATCH)]
    done = 0
    # API calls run in parallel; all database writes stay on this thread.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(scorer.score, b): b for b in batches}
        for fut in as_completed(futures):
            batch = futures[fut]
            try:
                results = fut.result()
            except Exception as e:  # one bad batch must not stop the run
                log.error("batch failed: %s", e)
                continue
            for r in batch:
                if r["id"] in results:
                    save(conn, r["id"], results[r["id"]], scorer.name)
                    done += 1
            conn.commit()
            log.info("scored %d / %d (%s)", done, len(rows), scorer.name)
    return done, scorer.name


def make_scorer():
    choice = env("VOC_SCORER").lower()
    if not choice:
        choice = ("gemini" if env("GEMINI_API_KEY") or _gcp_credentials_file()
                  else "claude" if env("ANTHROPIC_API_KEY") else "lexicon")
    if choice == "gemini":
        return GeminiScorer()
    if choice == "claude":
        return ClaudeScorer()
    return LexiconScorer()


def _payload(batch: list[dict]) -> str:
    return json.dumps([{
        "id": r["id"], "channel": r["channel"],
        "context": (r["context"] or "")[:600],
        # full article / forum post when we have it, else the snippet or comment
        "text": ((r["title"] + "\n" if r["title"] else "") +
                 (r.get("body") or r["text"] or ""))[:6000 if r.get("body") else 2000],
    } for r in batch], ensure_ascii=False)


# ------------------------------------------------------------------ Gemini --

def _to_gemini_schema(node):
    """JSON Schema -> Gemini responseSchema (OpenAPI subset): upper-case
    types, no additionalProperties."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "additionalProperties":
                continue
            out[k] = v.upper() if k == "type" and isinstance(v, str) else _to_gemini_schema(v)
        return out
    if isinstance(node, list):
        return [_to_gemini_schema(x) for x in node]
    return node


class GeminiError(RuntimeError):
    pass


def _gcp_credentials_file():
    """Service-account JSON for Vertex AI: VOC_GCP_CREDENTIALS, else the first
    service-account file in the project's secrets/ folder."""
    from pathlib import Path
    from .config import ROOT
    p = env("VOC_GCP_CREDENTIALS")
    if p:
        return Path(p) if Path(p).is_file() else None
    for f in sorted((ROOT / "secrets").glob("*.json")):
        try:
            if json.loads(f.read_text(encoding="utf-8-sig")).get("type") == "service_account":
                return f
        except (OSError, ValueError):
            continue
    return None


class GeminiScorer:
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    VERTEX_URL = ("https://{host}/v1/projects/{project}/locations/{loc}"
                  "/publishers/google/models/{model}:generateContent")

    def __init__(self):
        """Two ways in, same request body:
        * GEMINI_API_KEY      -> Gemini API (AI Studio key)
        * service-account file -> Vertex AI in VERTEX_LOCATION (default
          asia-south1, Mumbai: data processed in India, BRD NFR-02)."""
        self.model = env("GEMINI_MODEL", "gemini-2.5-flash")
        self.system = _system_prompt()
        self.schema = _to_gemini_schema(_schema())
        self.key = env("GEMINI_API_KEY")
        self.creds = None
        if self.key:
            self.url = self.URL.format(model=self.model)
            self.name = "gemini"
            return
        cred_file = _gcp_credentials_file()
        if not cred_file:
            raise GeminiError("No GEMINI_API_KEY and no service-account JSON (VOC_GCP_CREDENTIALS or secrets/)")
        from google.oauth2 import service_account
        self.creds = service_account.Credentials.from_service_account_file(
            str(cred_file), scopes=["https://www.googleapis.com/auth/cloud-platform"])
        loc = env("VERTEX_LOCATION", "asia-south1")
        host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
        self.url = self.VERTEX_URL.format(host=host, project=self.creds.project_id, loc=loc, model=self.model)
        self.name = "gemini-vertex"

    def _headers(self) -> dict:
        if self.key:
            return {"x-goog-api-key": self.key}
        if not self.creds.valid:
            from google.auth.transport.requests import Request
            self.creds.refresh(Request())
        return {"Authorization": f"Bearer {self.creds.token}"}

    def score(self, batch: list[dict]) -> dict[str, dict]:
        body = {
            "systemInstruction": {"parts": [{"text": self.system}]},
            "contents": [{"role": "user", "parts": [{"text": _payload(batch)}]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseSchema": self.schema, "temperature": 0},
        }
        for attempt in range(4):
            try:
                r = requests.post(self.url, json=body, timeout=120, headers=self._headers())
            except requests.RequestException as e:
                log.error("Gemini connection error: %s", e)
                return {}
            if r.status_code in (429, 500, 503):
                wait = 15 * (attempt + 1)
                log.warning("Gemini %s; retrying in %ss", r.status_code, wait)
                time.sleep(wait)
                continue
            if r.status_code >= 400:
                log.error("Gemini API error %s: %s", r.status_code, r.text[:400])
                return {}
            data = r.json()
            cand = (data.get("candidates") or [{}])[0]
            if cand.get("finishReason") not in (None, "STOP"):
                log.warning("Gemini batch ended with %s; using lexicon scorer for it",
                            cand.get("finishReason"))
                return LexiconScorer().score(batch)
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
            try:
                results = json.loads(text)["results"]
            except (json.JSONDecodeError, KeyError, TypeError):
                log.error("unparseable Gemini response; batch left unscored")
                return {}
            ids = {r["id"] for r in batch}
            return {d["id"]: d for d in results if d.get("id") in ids}
        log.error("Gemini still rate limited; batch left unscored for the next run")
        return {}


# ------------------------------------------------------------------ Claude --

def _schema() -> dict:
    keys = list(aspects().keys())
    return {
        "type": "object",
        "properties": {"results": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "relevant": {"type": "boolean"},
                "overall_sentiment": {"type": "string", "enum": SENTIMENTS},
                "overall_score": {"type": "number"},
                "confidence": {"type": "number"},
                "aspects": {"type": "array", "items": {
                    "type": "object",
                    "properties": {
                        "aspect": {"type": "string", "enum": keys},
                        "sentiment": {"type": "string", "enum": SENTIMENTS},
                        "score": {"type": "number"},
                    },
                    "required": ["aspect", "sentiment", "score"],
                    "additionalProperties": False,
                }},
            },
            "required": ["id", "relevant", "overall_sentiment", "overall_score", "confidence", "aspects"],
            "additionalProperties": False,
        }}},
        "required": ["results"],
        "additionalProperties": False,
    }


def _system_prompt() -> str:
    cat = catalog()
    lines = [f"- {k}: {a.label} ({a.family})" for k, a in aspects().items()]
    models = ", ".join(p.name for p in cat.products.values())
    return f"""You score public social-media and news mentions about Mahindra & Mahindra vehicles for an internal Voice of Customer dashboard read by Mahindra leadership.

For each mention return:
- relevant: true only if the mention is about a Mahindra vehicle, the Mahindra brand, or owning / buying / servicing one. False for unrelated uses of the words (the Thar desert, a scorpion, spam, giveaway bots, comments with no opinion or information), and false for classified ads and listings (used-car or used-tractor "for sale" pages, dealer stock lists, image galleries) — they carry no public opinion.
- overall_sentiment: the author's net stance toward Mahindra or the named vehicle — positive, negative, neutral (informational, a question), or mixed (clear praise and clear complaint).
- overall_score: -1.0 (very negative) to 1.0 (very positive); 0 for neutral.
- confidence: 0.0-1.0, how sure you are of the overall reading. Use below 0.5 for sarcasm you cannot resolve, very short text, or unclear target.
- aspects: every aspect the mention actually expresses a view or fact about, each with its own sentiment and score (-1..1). Use only these keys:
{chr(10).join(lines)}
  Use "competitor" when the mention compares with another brand; "other" only if nothing else fits. Return an empty list when no aspect is discussed. Do not invent aspects.

Mentions may be English, Hindi, or Romanised Hindi (Hinglish); read them in their own language. Judge sentiment toward Mahindra, not toward a competitor named in the same text. The "context" field is the video or post title the comment was left under, or for a forum reply the post it quotes — use it to resolve what "it" or "this car" refers to, but score the mention's own words, not the context's.

Known Mahindra products: {models}.

Return one result per input id, in any order."""


class ClaudeScorer:
    name = "claude"

    def __init__(self):
        import anthropic  # imported lazily so offline mode needs no key
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model = env("VOC_SCORING_MODEL", "claude-opus-5-5")
        self.system = _system_prompt()
        self.schema = _schema()

    def score(self, batch: list[dict]) -> dict[str, dict]:
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",  # a declined batch is retried on a fallback model
                system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": self.schema}},
                messages=[{"role": "user", "content": _payload(batch)}],
            )
        except self.anthropic.RateLimitError:
            log.warning("rate limited; this batch stays unscored and is retried next run")
            return {}
        except self.anthropic.APIStatusError as e:
            log.error("Claude API error %s: %s", e.status_code, e.message)
            return {}
        except self.anthropic.APIConnectionError as e:
            log.error("Claude API connection error: %s", e)
            return {}
        if resp.stop_reason in ("refusal", "max_tokens"):
            log.warning("batch ended with %s; falling back to lexicon scorer", resp.stop_reason)
            return LexiconScorer().score(batch)
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            data = json.loads(text)["results"]
        except (json.JSONDecodeError, KeyError):
            log.error("unparseable scoring response; batch left unscored")
            return {}
        ids = {r["id"] for r in batch}
        return {d["id"]: d for d in data if d["id"] in ids}


# ----------------------------------------------------------------- Lexicon --

POS = {"good", "great", "excellent", "awesome", "amazing", "love", "loved", "best", "superb",
       "fantastic", "smooth", "comfortable", "reliable", "powerful", "beast", "happy", "satisfied",
       "recommend", "worth", "solid", "impressive", "beautiful", "perfect", "nice",
       "mast", "zabardast", "badhiya", "accha", "achha", "shandaar", "jabardast", "बढ़िया", "शानदार", "अच्छा"}
NEG = {"bad", "worst", "poor", "pathetic", "terrible", "horrible", "issue", "issues", "problem",
       "problems", "broke", "broken", "faulty", "defect", "delay", "delayed", "expensive", "noisy",
       "rattle", "disappointed", "disappointing", "useless", "waste", "never", "rude", "complaint",
       "leak", "leaking", "fail", "failed", "failure", "stuck", "unresolved", "hike",
       "bekar", "bakwas", "ghatiya", "बेकार", "खराब", "kharab"}
NEGATORS = {"not", "no", "never", "nahi", "nahin", "नहीं"}
_SENT_SPLIT = re.compile(r"[.!?\n।]+")
_WORD = re.compile(r"[\wऀ-ॿ']+")


def _polarity(sentence: str) -> int:
    words = _WORD.findall(sentence.lower())
    s = 0
    for i, w in enumerate(words):
        sign = -1 if i and words[i - 1] in NEGATORS else 1
        if w in POS:
            s += sign
        elif w in NEG:
            s -= sign
    return s


class LexiconScorer:
    name = "lexicon"

    def score(self, batch: list[dict]) -> dict[str, dict]:
        out = {}
        aspect_list = list(aspects().values())
        for r in batch:
            text = " ".join(x for x in (r["title"], r["text"]) if x)
            total, found = 0, {}
            for sent in _SENT_SPLIT.split(text):
                low = sent.lower()
                p = _polarity(sent)
                total += p
                for a in aspect_list:
                    if any(re.search(r"(?<!\w)" + re.escape(h) + r"(?!\w)", low) for h in a.hints):
                        found.setdefault(a.key, 0)
                        found[a.key] += p
            label = "positive" if total > 0 else "negative" if total < 0 else "neutral"
            if total == 0 and found and any(v > 0 for v in found.values()) and any(v < 0 for v in found.values()):
                label = "mixed"
            score = max(-1.0, min(1.0, total / 3))
            out[r["id"]] = {
                "relevant": bool(r.get("products")) or "mahindra" in text.lower(),
                "overall_sentiment": label, "overall_score": score,
                "confidence": 0.55 if total else 0.4,
                "aspects": [{"aspect": k, "score": max(-1.0, min(1.0, v / 2)),
                             "sentiment": "positive" if v > 0 else "negative" if v < 0 else "neutral"}
                            for k, v in found.items()],
            }
        return out
