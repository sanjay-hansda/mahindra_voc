# Mahindra Voice of Customer — prototype

Collects public conversation about Mahindra vehicles, scores every mention by
aspect, and shows it as the two views the BRD
(`Mahindra_Voice_of_Customer_Intelligence_BRD_v1.0.docx`) asks for:

* **Sentiment Analysis**: the Mahindra → model → variant tree, positive and negative share with movement, top reasons, an insight card, and click-through to the evidence.
* **Social Pulse**: KPIs, pulse score, volume over time, mix by channel and product, the aspect table, the strongest and weakest quotes, and a searchable feed.

Both views share one filter set (business unit, channel, date range, comparison) and one counting rule, so their numbers reconcile. Print gives an A4 briefing.

## Quick start (sample data, no keys)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m voc seed-sample        # 2,500 SYNTHETIC mentions, clearly flagged
.venv\Scripts\python -m uvicorn app.server:app --port 8000
```

Open http://localhost:8000. While sample rows exist, a yellow **Sample data** banner shows. Never present these numbers as real public opinion.

## Real data

1. `copy .env.example .env` and fill in the keys you have:
   | Key | Where | Cost |
   |---|---|---|
   | `YOUTUBE_API_KEY` | Google Cloud Console → enable *YouTube Data API v3* → Credentials → API key | Free, 10,000 units a day |
   | `REDDIT_CLIENT_ID` / `SECRET` | reddit.com/prefs/apps → *create app* → type **script** | Free at this volume |
   | `GEMINI_API_KEY` | aistudio.google.com/apikey (use the same Google Cloud project) | Free tier, or pay per use with billing on |
   | `ANTHROPIC_API_KEY` (optional alternative) | platform.claude.com → API keys | Pay per use |
   News (publisher RSS feeds + Google News) needs no key. Team-BHP is loaded
   from files Team-BHP provides: put them in `data\teambhp\` (see *Team-BHP* below).

   **Or keep all secrets in `secrets\`** (git-ignored): put the keys in
   `secrets\keys.json` as `{"YOUTUBE_API_KEY": "…", "REDDIT_CLIENT_ID": "…", …}`
   using the same names as above. It fills any key `.env` leaves empty. Set
   `VOC_KEYS_FILE` in `.env` to use a different path. Service-account JSON
   files for Google Cloud go in the same folder. Leave `secrets\` out when you
   zip or share the project.
2. Collect and score:
   ```powershell
   .venv\Scripts\python -m voc purge-sample           # remove the demo rows
   .venv\Scripts\python -m voc collect --days 30      # first backfill
   .venv\Scripts\python -m voc score                  # Gemini scoring (or --offline)
   .venv\Scripts\python -m voc stats
   ```
3. To keep it fresh, click **↻ Refresh data** in the dashboard header, or run
   `python -m voc run` (for example daily from Windows Task Scheduler, NFR-05).
   Both collect every channel that has keys, from the last successful run up to
   now, read the Team-BHP folders if a file in them was added or changed, then
   score the new mentions. A lock (`data/ingest.lock`) allows only one
   ingestion at a time. The button's log is `data/ingest-ui.log`.

Without a Gemini (or Claude) key, `score` uses an offline keyword scorer. It's fine for wiring things up but too crude for leadership numbers.

## How it works

```
collectors (youtube / reddit / news)  +  teambhp_import.py (Team-BHP's data, from files)
   → articles.py    polite full-text reader for news links (robots.txt, rate limits)
   → normalize.py   clean, language (en/hi), dedupe, tag to catalog models
   → SQLite         data/voc.db
   → scoring.py     Gemini (or Claude): relevance, overall sentiment, per-aspect sentiment, confidence
   → analytics.py   one filtered set → tree, card, pulse, evidence
   → app/server.py  FastAPI JSON API + static dashboard (app/static)
```

| Path | Purpose |
|---|---|
| `config/catalog.yaml` | Models, variants, business units, aliases. The Company owns this file; add a model here, run `python -m voc retag` so stored mentions pick it up, and restart (FR-39). |
| `config/aspects.yaml` | Aspect catalogue and the on-screen reason labels (FR-33). |
| `config/queries.yaml` | Search terms, subreddits, and volume limits per channel. |
| `voc/analytics.py` | Every counting rule (see the module docstring). |

### Counting rules (also shown in the UI)
* Shares count unique mentions by overall sentiment. Mentions below `VOC_CONFIDENCE_FLOOR` are listed but held out of share.
* Reasons and the aspect table count aspect sentiment. One mention can carry several aspects.
* The Mahindra row counts every mention once, including brand-only mentions. It is not the sum of the models.
* A comment counts for the model named in its own text, or failing that the model in the title of the video or post it sits under.
* No comparison window means movement shows "—", never 0.
* *Strongest positive* / *loudest negative*: the highest / lowest score; ties go
  to the higher confidence, then more likes (Team-BHP: thanks), then more aspects.
* **Voice** filter (default *Public voice*): *Public voice* is owners, viewers and
  forum members (YouTube comments, Reddit, Team-BHP). *Press & creators* is
  publishers' articles and YouTubers' own videos. *All voices* counts both and
  adds a "public vs press" comparison to Social Pulse. Picking News switches
  Voice to Press, since News has no public voice.

## Channel coverage (BRD §13.1: no silent holes)
| Channel | Status |
|---|---|
| YouTube | ✅ videos and top-level comments (official API) |
| Reddit | ✅ posts and top-level comments in the configured subreddits (official API) |
| News | ✅ publisher RSS feeds (full article text) + Google News search (headline and snippet only), English and Hindi |
| Team-BHP | ✅ team-bhp.com forum posts about Mahindra (opening posts and replies), loaded from files with Team-BHP's permission (put them in `data\teambhp\`, then Refresh; see below). No live collector |
| X | ❌ needs a paid X API tier |
| Instagram / Facebook | ❌ needs Meta Graph API app review; only hashtag search and owned pages are available |
| Other owner forums | ❌ not built (Should Have) |

### News: what is read, and how
* **Publisher feeds** (`news.feeds` in `config/queries.yaml`): ZigWheels, Cartoq,
  RushLane, Motoroids, MotorOctane, Autopunditz, Autocar Professional, Amar Ujala,
  Navbharat Times. Only items naming Mahindra or a catalog model are kept. The
  sentiment is scored on the **full article**: from the feed when it carries it,
  otherwise read from the article page.
* **Google News** search finds stories from 200+ more publishers (Autocar India,
  CarAndBike, HT Auto…), but its links point at Google, so only the headline and
  snippet are scored. The feed shows a *headline only* badge on these.
* The same story from both routes is kept once (feed copy wins). An older
  headline-only row that a feed later carries in full is upgraded and re-scored.
* Full-text reading rules: robots.txt obeyed (wildcards and Crawl-delay
  included); one request at a time per site, at least 1.5 s apart; a
  self-identifying User-Agent; a site that answers with bot protection
  (Cloudflare, Sucuri, Akamai, CAPTCHA) is skipped, **never bypassed**.
  Gaadiwaadi and ET Auto refuse automated readers, so they arrive only as
  Google News headlines.
* The full text is used for scoring only. The dashboard shows a short excerpt
  and links to the publisher.

### Team-BHP
The Team-BHP channel holds only posts from the team-bhp.com forum, and only
posts about Mahindra. Team-BHP content found through other channels (for
example Google News headlines of Team-BHP threads) stays in those channels.

* **Source.** The website is behind a Cloudflare bot check, so this project
  makes no requests to it; Team-BHP provides the data: thread pages saved
  before their written permission of 2026-12-11 (`data_mahindra`,
  `data_junk`), and from here on their exports, as markdown in the same layout
  (one file per thread page).
* **Updating.** Put each delivery in `data\teambhp\` (a subfolder per
  delivery is fine) and click **↻ Refresh data**. Refresh reads every page in
  the folders listed under `teambhp.folders` in `config/queries.yaml` when a
  file there was added or changed (about 30 s for today's 3,541 pages) and
  skips them otherwise; older pages stay so replies can be matched to the posts
  they quote. If most pages in a folder have no posts the importer can read,
  the refresh reports it: their layout differs and the parser needs adjusting.
  By hand: `python -m voc import-teambhp [folders]` (the configured folders by
  default; `--dry-run` to count first, `--since YYYY-MM-DD` to limit by date,
  `--no-score` to score later).
* **Conditions.** Credit Team-BHP (team-bhp.com) as the source: the dashboard
  footer and every post's link do. No commercial redistribution, so the pages,
  exports and database stay out of this repository. Raw files are deleted
  when the project concludes.
* Each post becomes one mention: thread = first post, reply = every other
  post, linked to `#post<id>`. Importing the same post again never counts it
  twice, and a post already stored is not updated (its Thanks count stays as
  first read). A page delivered twice is read from the copy with more posts.
* Quoted text, moderators' notes and profile lines are removed so each post is
  scored on its own words. Quotes are matched against the quoted post when it
  is on disk; otherwise only the first quoted paragraph is dropped.
* The dashboard shows a post's opening, or, when the opening never names
  Mahindra or a model, the post from the first sentence that does (marked
  "…"). Team-BHP's *Thanks* count is stored as the post's likes.
* Only Mahindra posts are kept: the post names Mahindra or a catalog model, or
  its thread title does, or it quotes a post that does. A reply kept through
  its quote (often in a thread about another brand) carries the quoted lines
  as its context, so Gemini can tell what it answers and it counts for the
  quoted model. Posts that Gemini's relevance check judges not about Mahindra
  are then held out of every view and count.
* Team-BHP's robots.txt opts out of AI-*training* crawlers. We only classify
  posts (Gemini on Vertex, which does not train on the data); we do not train
  models on them.
* Tests: `.venv\Scripts\python tests\test_teambhp_import.py`.

## Gemini through Vertex AI (what this project uses now)
Put a Google Cloud service-account JSON in `secrets/` (git-ignored) or set `VOC_GCP_CREDENTIALS`. With no `GEMINI_API_KEY`, the scorer calls Gemini on Vertex AI in `VERTEX_LOCATION` (default `asia-south1`, Mumbai). Vertex is billed to the project and Google does not train on the data.

## Data-use note for the scoring API
On Gemini's **free tier**, Google may use what you send to improve its products. BRD NFR-03 says Mahindra mention text must not train a general model, so turn on billing for the project (paid tier) before scoring real data for leadership.

## Not in this prototype (production items)
Directory sign-on and roles (FR-01/02/04), audit log (FR-41), admin UI (FR-39 is covered by the YAML files for now), India hosting (NFR-02), alerts and exports (SH-04/05).
