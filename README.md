<p align="center"><img src="web/logo.svg" alt="Rila" width="180"></p>

# Rila — video grounding for language models

[![ci](https://github.com/jay7-tech/rila/actions/workflows/ci.yml/badge.svg)](https://github.com/jay7-tech/rila/actions/workflows/ci.yml)

**Language models are blind to the last few hours. Short-form video is not.**

A flooded underpass, a cancelled train, a queue around the block — someone posts a reel about it long
before it reaches a news site or a blog, which is where retrieval-augmented models go looking. The
reason nobody grounds a model on that footage is obvious: a reel is unverified, often recycled, and
sometimes staged.

Rila is the layer that makes it citable. It reads recent video — speech and on-screen text, any
language — keeps only claims it can match to words that were demonstrably said, and scores each one by
how many **independent uploaders** said the same thing. The output is structured claims with their
proof attached, exposed over REST and as an **MCP server**, so a model can call it mid-generation.

```
GET /api/ask?q=is+the+metro+running
```
```jsonc
{ "claim": "Purple line metro delayed at Indiranagar, huge crowd on the platform",
  "status": "corroborated", "confidence": 0.72, "independent_sources": 3,
  "citations": [ { "quote": "trains are not moving at Indiranagar",
                   "deep_link": "https://youtu.be/…?t=15", "heard_in": "speech",
                   "creator": "metrodaily", "observed_at": "2026-12-19T14:02:00" } ] }
```

## How it decides what to believe

Four ideas, all in `app/live/corroborate.py`, all unit-tested without a GPU or a network:

1. **Nothing is kept that cannot be quoted.** The extractor must return a verbatim quote; a
   deterministic fuzzy check then confirms the quote really occurs in the transcript, the on-screen
   text or the caption, and records *which* and at what second. Unprovable claims are dropped and
   counted.
2. **Independent uploaders, not videos.** Confidence saturates in the number of distinct creators —
   one account posting the same thing three times stays at one source, because re-uploads are the
   commonest way a false claim counterfeits corroboration.
3. **Contradiction is not support.** Two clips about one event quoting "200 people" and "2000 people"
   mark the finding *disputed* and halve its confidence rather than reinforcing each other.
4. **Topic-aware decay.** Traffic is stale in three hours; a shop opening is not. A single global
   half-life either buries live incidents or keeps dead ones alive, so each finding decays at its
   topic's rate (`app/live/topics.py`), classified in code rather than by a model so the label is
   stable across re-runs and free to compute on every request.
5. **No prose.** The service never summarises in its own words. A grounding service that writes
   inserts a second unverifiable generation step between the video and the answer; the caller gets
   claims, confidence and the exact words said, and does its own writing.

Evidence spoken aloud or shown on screen outranks a caption, which costs nothing to write. Confidence
decays with a six-hour half-life, because "the road is flooded" is worthless tomorrow. Creator track
record is the share of that uploader's past claims that survived the quote check, smoothed toward
neutral so a new account is not punished for being new.

## The surface

| | |
|---|---|
| `/live` | public page: a briefing, a question box, verdict buttons, and a box to contribute a link |
| `GET /api/digest` | the briefing: findings grouped by topic, ordered by confidence × how much the topic matters |
| `GET /api/ask?q=` | corroborated findings for a question |
| `GET /api/live` | everything corroborated lately, no question needed |
| `POST /api/live/submit` | add a public video to the shared corpus (rate limited, SSRF-checked) |
| `POST /api/live/feedback` | mark a claim accurate or wrong; this is what trains creator track record |
| `GET /api/live/creators` | every creator's learned score, with the counts behind it |
| `GET/POST/DELETE /api/watches` | standing searches that keep the corpus current (writes need the admin token) |
| MCP | `ask_live`, `whats_happening`, `check_claim` — stdio or streamable HTTP |

### Keeping itself current

Nothing useful happens if a human has to paste every link, so `app/live/discover.py` runs searches
through yt-dlp (no API key, no quota), filters to recent short clips, remembers every URL it has
already offered, and queues the rest through the normal job queue. A **watch** is a standing search
the worker re-runs on a schedule:

```
docker compose exec api python -m app.cli live-watch add "traffic" --place Bengaluru --every 60
docker compose exec api python -m app.cli live-watch list
docker compose exec api python -m app.cli live-discover "flooding Bengaluru" --queue
docker compose exec api python -m app.cli live-digest --hours 24
```

Discovery only produces candidate URLs; downloads go through the queue, so a search that suddenly
returns fifty clips queues its cap and records the rest as seen rather than melting the worker.

### Learning who to trust

Creator track record starts at a neutral 0.5 and is learned from two signals: the share of a
creator's claims that survived the quote check, and reader verdicts from the page. Verdicts get a
weaker prior and a faster ramp, because the two measure different things — passing the quote check
only proves the creator really said what was extracted, while a verdict says whether it was true. A
creator with a perfect quote-check record and six verdicts of "wrong" is a reliable narrator of false
things, and scores 0.29 rather than 0.44.

Rila also remains a private map of places and offers you have saved — that pipeline is unchanged and
is what feeds the corpus. See [Technical reference](#technical-reference).

## Architecture

```mermaid
flowchart LR
  subgraph Clients
    PWA["Web app (installable PWA)"]
    BOT["Telegram bot (optional)"]
  end
  PWA -->|"REST + X-Rilla-Token"| API
  BOT --> API
  MCP["Any LLM via MCP<br/>ask_live · check_claim"] --> API
  subgraph Rila
    API["API (FastAPI)"] -->|"enqueue job"| DB[("Postgres 16<br/>PostGIS + pgvector")]
    W["Worker (scale with --scale worker=N)"] -->|"claim: FOR UPDATE SKIP LOCKED"| DB
    W --> PER["Perception<br/>ffprobe/ffmpeg, Whisper, Tesseract"]
    PER --> DOC["VideoDocument<br/>one timestamped timeline"]
    DOC --> EXT["Extraction<br/>Groq LLM, quote grounding, price/date checks"]
    EXT --> GEO["Geocoding<br/>Nominatim + DB cache"]
    GEO --> DB
    API --> SRCH["Search<br/>BM25F + dense, RRF, MMR"]
    API --> TASTE["Taste model<br/>online logistic regression"]
    API --> CORR["Corroboration<br/>cluster claims, count independent uploaders"]
    CORR --> DB
    API --> PLAN["Planner<br/>cheapest insertion + 2-opt"]
    SRCH --> DB
    TASTE --> DB
    PLAN --> DB
  end
```

Code map: `app/sources` (safe links, uploads) → `app/perception` (speech, frames, OCR) → `app/core` (timeline, grounding, fact checks) → `app/services` (extract, geocode, process, query, worker) → `app/recs` (retrieval, taste, reliability, planner, ranking) → `app/api.py` + `web/`. Evaluation lives in `app/evalkit` and `eval/`.

## Why these choices

- **Quote-then-verify instead of trusting the LLM.** A language model will happily invent a venue. Forcing a verbatim quote and checking it with `rapidfuzz` (threshold 85, tolerant of OCR and ASR slips) turns "the model said so" into something testable, and gives the UI a timestamp to show.
- **Postgres for everything (PostGIS + pgvector + the job queue).** One system to run, back up and test. `FOR UPDATE SKIP LOCKED` is enough for a queue at this scale; no Redis or broker to operate.
- **Groq-hosted models behind a fallback chain** (`gpt-oss-120b` → `gpt-oss-20b` → `llama-3.1-8b-instant`) because it is fast and has a free tier. The cost is that captions, transcripts and (with `ASR_ENGINE=auto`) audio leave the machine; `ASR_ENGINE=local` keeps audio local.
- **Small, inspectable ML over a big opaque model.** The taste model is hashed-feature logistic regression retrained on demand from the event log, so it can show *why* it recommends something, needs no training infrastructure and is cold-start safe (it declines to personalise below 3 events).
- **Tesseract + Whisper rather than a vision-language model** for perception: cheap, offline-capable and testable. Stylised fonts are its weak spot (see Limitations).
- **Vanilla JS PWA, no build step.** Nothing to compile, easy to review, installable on Android.

## Run it

Live deployment (free, no card): see [deploy/DEPLOY.md](deploy/DEPLOY.md).

Requirements: Docker Desktop. On Windows there is a one-command launcher.

```
copy .env.example .env          # set GROQ_API_KEY and POSTGRES_PASSWORD (BOT_TOKEN is optional)
.\rila up                       # builds, starts, checks, opens the browser signed in
.\rila demo                     # sample places and offers so every screen has data
```

Without the launcher:

```
docker compose build
docker compose up -d
docker compose exec api python -m app.cli doctor                  # checks every dependency
docker compose exec api python -m app.cli make-user "Your Name"   # prints your sign-in link
docker compose exec api python -m app.cli demo "Your Name"        # sample data
```

Then open **http://localhost:8000/live**. To fill the corpus immediately with clearly-labelled demo
claims (they exercise all four confidence states), run
`docker compose exec api python -m app.cli live-demo "Your Name"`. For real claims, put public short
links in a file and run `python -m app.cli batch links.txt` — roughly a minute or two per clip on CPU.

The MCP server: `python -m app.live.mcp_server` for stdio, or `--http` to serve it on `/mcp`.

Other launcher commands: `.\rila status`, `logs`, `restart`, `test`, `eval`, `label`, `public`, `down`; `.\rila help` lists all.
Scale processing with `docker compose up -d --scale worker=3`. Tests: `pip install -r requirements-dev.txt && pytest` (SQLite; set `TEST_DATABASE_URL` for the PostGIS + pgvector tests).

## Results

Every number here comes from a command in this repository. Anything that has not been measured says so. The tables are generated by `python scripts/update_readme_results.py` from `eval/runs/*.json` and `docs/bench.json`.

<!-- RESULTS:START -->
### Extraction accuracy

Cases in `eval/cases/`: 0 hand-labelled, 23 captured but not labelled yet, 3 synthetic (never counted).

| Metric | Value |
|---|---|
| Labelled cases scored | not measured |
| Precision | not measured |
| Recall | not measured |
| F1 | not measured |
| Kind accuracy | not measured |
| Grounded rate | not measured |
| Brier score | not measured |
| ECE (5 bins) | not measured |

No evaluation run has been saved yet (`.\rila label`, then `.\rila eval --save`).
<!-- RESULTS:END -->

<!-- PERF:START -->
### Latency and job time

Measured by `scripts/bench.py` on 2026-12-02: in-process (FastAPI TestClient, no network), database SQLite, Linux, Python 3.13.18, 2 CPUs, 100 timed calls per endpoint after one warm-up call (p50/p95 are nearest-rank). Semantic (dense vector) search leg used: no, the embedding model was not available, so search ran BM25F only.

| Saved items | `/api/near` p50 | `/api/near` p95 | `/api/search` p50 | `/api/search` p95 |
|---|---|---|---|---|
| 10 | 7.22 ms | 10.19 ms | 5.82 ms | 8.47 ms |
| 1010 | 65.54 ms | 129.05 ms | 75.68 ms | 135.04 ms |
| 5010 | 351.66 ms | 502.62 ms | 433.57 ms | 647.47 ms |

The 10-item row is the demo data; larger rows add synthetic items around the same centre.
Docker + PostGIS + pgvector (the production stack): not measured. Run `python scripts/bench.py --url http://localhost:8000 --token <token> --save docs/bench.json`.

Average job time from `/api/metrics`: not measured (no job had finished in the measured database).
<!-- PERF:END -->

## Security

- **SSRF guard** (`app/sources/safeurl.py`): only `http(s)` links on an allow-list of video sites; no credentials in the URL; the host is resolved and refused unless **every** address is public (`ipaddress.is_global`).
- **Uploads:** the file type is decided by `ffprobe`, not the name or the browser's content type; stored under random names; size-limited; deleted as soon as the job finishes. Raw video is never kept, only the derived timeline and facts.
- **No shell:** `ffmpeg`, `ffprobe` and `tesseract` are called with argument lists (`subprocess.run([...])`), never through a shell, with timeouts; `--` guards file names.
- **Sign-in tokens:** random 192-bit tokens, stored only as a SHA-256 hash; sent in a header, never accepted in the API query string; sign-in links carry the token in the URL fragment so it never reaches server logs or Referer headers. A new `/web` link replaces the old one.
- **Access control:** sign-up is closed unless an `INVITE_CODE` is set (compared in constant time) or `OPEN_SIGNUP=1`; sign-up, submissions and feedback are rate limited; every query is scoped to the signed-in user; `/api/metrics` can require a bearer token.
- **Logs:** structured JSON; request logs never include query strings; bot tokens and API keys are redacted from log lines.
- **Secrets:** `.env`, `cookies/` and the LLM cache are git-ignored; CI never needs a key.

## Limitations

- **The corroboration thresholds are not tuned on labelled data.** The similarity bars (0.78 cosine, 0.55 lexical overlap) and the confidence weights were set by hand and checked against hand-written cases, not fitted. Whether "corroborated" claims are right more often than "unconfirmed" ones is **not measured**.
- **Nothing decides which videos to ingest.** Links are submitted by hand or in a batch; there is no crawler watching a trending feed, so the corpus is only as current as the last batch.
- **Ingestion is the bottleneck**, roughly a minute or two per clip on CPU, mostly Whisper. "Live" means on-demand plus a pre-built corpus, not a real-time stream.
- **Accuracy is not yet measured on real videos.** 23 captured cases exist in `eval/cases/` but none is hand-labelled yet, so precision and recall are "not measured" (see Results). The labelling tool is `.\rila label`.
- **Latency was measured on SQLite, in-process.** On the PostGIS/pgvector stack it is "not measured". On SQLite, nearby and search are computed in Python and grow roughly linearly with saved items (see the scaling table); the BM25 index is rebuilt per request.
- **Rate limiting is in memory, per process:** it does not hold across several API replicas.
- **The link check resolves DNS once.** It does not pin the resolved address or re-validate redirects that the downloader follows, so DNS rebinding is not fully closed.
- **Speech and OCR:** quality on Kannada and other Indian languages depends on the Whisper model; Tesseract struggles with stylised fonts.
- **Search embeddings are English** by default (`bge-small-en-v1.5`); a multilingual 384-d model is a drop-in, Kannada/Tamil/Telugu need a wider vector column and a migration.
- **Date repair understands English month and weekday names only.**
- **Instagram can block the downloader;** public YouTube shorts work without a login. Geocoding uses public Nominatim (1 request per second, cached).
- **Plans use straight-line distance** with a detour factor, not a routing engine.
- **Tokens cannot be shown again** (only hashes are stored), so `/web` issues a fresh link and signs the old one out.

## Roadmap

1. Tune the corroboration thresholds against labelled events and publish whether the confidence bands separate true from false claims.
2. A trending-feed crawler so the corpus keeps itself current.
3. Cross-language corroboration: the same event reported in Kannada and English should count as two sources, which needs the multilingual embedding model below.
4. Label the captured cases and publish precision / recall / F1 and calibration here.
5. Measure on the Docker + PostGIS stack and add a spatial-index benchmark.
6. Vision-language OCR option for stylised on-screen text.
7. Own place database (Overture) instead of public Nominatim.
8. Multilingual embeddings for Kannada, Tamil and Telugu (column migration + `reembed`).
9. Precomputed search index and a shared (Postgres or Redis) rate limiter for several API replicas.
10. Hosted deployment: see deploy/DEPLOY.md.

---

## Technical reference

## What you can do with your saved reels
- **Near me / All saved:** ranked by distance, time left, your learned tastes and how reliable the creator is. Each card has *Like*, *I went* and *Not for me*; hidden items disappear from Near me and from plans.
- **Places:** the same venue seen in several reels is merged into one card (reels, creators, prices, live offers, best proof). `GET /api/places`.
- **Plan:** `GET /api/plan?lat=&lon=&minutes=` picks the best nearby saved places and orders them into a route that fits your time, respecting offer start and end times. Times are estimates from straight-line distance.
- **You:** shows what Rila has learned (interest per category) and how reliable each creator is, with the numbers behind it. `GET /api/me/interests`, `GET /api/creators`.
- Feedback is stored in a new `events` table (migration 0003). Run `docker compose up -d migrate` or restart the stack to apply it.
- UI smoke test: `npm i jsdom && node web/test/ui_smoke.js`.

## Speech and OCR engines
- `ASR_ENGINE=auto` (default) uses Groq Whisper large-v3 when `GROQ_API_KEY` is set, otherwise local faster-whisper. If Groq fails it falls back to local. **Audio is sent to Groq unless `ASR_ENGINE=local`.**
- `OCR_LANGS` defaults to `eng+hin+kan+tel`; `OCR_MIN_CONF_NONLATIN` filters junk in non-Latin scripts.
- Items whose venue name does not appear in the caption, speech or on-screen text are dropped (counted as `ungrounded_dropped`).
- Prices are checked against the source: a number nobody said or showed is removed (`price_dropped`). Dates are repaired in code (`app/core/facts.py`): an end date the creator spelled out ("till 30 Nov", "until Sunday") overrides the model's arithmetic (`end_corrected`); impossible dates are dropped (`dates_dropped`, `end_before_posting`, `date_too_far`). English month and weekday names only for now.

## Search, taste and reliability (ML)
- **Search** (`app/recs/retrieval.py`): BM25F over weighted fields (venue and title count more than the summary) with typo tolerance, fused with dense-vector search by Reciprocal Rank Fusion (k=60), then diversified with Maximal Marginal Relevance so one venue does not fill the page. Falls back to words only if the embedding model is unavailable. Press `/` or Ctrl+K in the app.
- **Taste model** (`app/recs/taste.py`): online logistic regression over hashed item features (category, creator, area, price band, content words), trained by SGD with L2 and 30-day recency decay from your likes, visits, opens and hides. Retrained on demand from the event log, nothing stored. `GET /api/foryou` blends p(like), the distance/urgency rank score and an exploration bonus, then diversifies, and returns the reasons.
- **Reliability** (`app/recs/reliability.py`): every saved item carries a transparent 0-1 score (quote found in the video, how it was seen, map pin, creator track record, reels that mention it). Tap the pips on a card to see the parts. `python -m app.cli eval` now also reports Brier score and ECE, so you can check that "high" really means mostly right once you have labelled cases.

## Multilingual search and measuring the taste model
- **Hindi / Hinglish queries:** set `EMBED_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` in `.env` (same 384 size, about 220 MB), run `.\rila restart`, then `.\rila reembed` so every saved item gets a vector from the new model (vectors from different models cannot be compared). It covers Hindi, Marathi, Gujarati and Urdu but not Kannada, Tamil or Telugu; a model that does (multilingual-e5-large, 1024 numbers) needs a migration to widen the column first, and Rila refuses to start it with a clear message until then.
- **`.\rila recs-eval`** replays your likes and visits in time order and reports hit@k, MRR and NDCG@k for the taste model against a category-count baseline and chance. Needs a few dozen real actions to mean anything.

## Labelling the test videos
`.\rila label` walks through each unlabelled eval case: it shows the caption, transcript and what the model extracted, and you press Enter if it is right, or fix it with one short command (`d 2` delete, `k 2 offer` change kind, `v 2 New name`, `a place | Name | City` add a missed one, `n` nothing to save, `?` help). Answers are saved to `eval/cases/` after each case. Then `.\rila eval` gives precision, recall, F1 and the calibration numbers.

## Running under load

- **Durable queue.** Jobs live in Postgres. Workers claim with `FOR UPDATE SKIP LOCKED`, so `docker compose up -d --scale worker=3` is safe: no two workers take the same job and none blocks another. Each running job sends a heartbeat; a job whose worker died is taken back after `JOB_LEASE_SECONDS` (never because *another* worker restarted).
- **Retries.** An outage or bug is retried after 30 s, 2 min and 8 min (`JOB_MAX_ATTEMPTS`, default 3); a bad link or file fails at once. The user is told only about the final result. Uploads are kept while a retry is pending and deleted when the job finishes for good.
- **No duplicates.** Sending a link that is already queued or running returns the existing job.
- **Metrics.** `GET /api/metrics` (Prometheus text): jobs by status, oldest queued age, average job time, done/failed in the last hour, retrying jobs, items, users. Set `METRICS_TOKEN` to protect it.
- **Test on real Postgres.** `TEST_DATABASE_URL=postgresql://... pytest tests/test_queue_postgres.py` (use a throwaway database) runs 8 threads against 60 jobs and checks each is taken exactly once.
- Migration `0004` adds the queue columns; run `.\rila up` as usual (the `migrate` service applies it).

- Migration `0005` stores only a SHA-256 of each sign-in token (existing links keep working).
- Logging: `LOG_FORMAT=json` (default) or `text`, `LOG_LEVEL`.
- Benchmark: `python scripts/bench.py --url http://localhost:8000 --token <your token> --save docs/bench.json` (or `--inprocess`), then `python scripts/update_readme_results.py`.

### Let testers in

1. Set `INVITE_CODE=somesecret` in `.env`, then `docker compose up -d`. Testers sign up in the web app with that code.
2. Give the web app a public address: `docker compose --profile public up -d`, read the `https://...trycloudflare.com` address from `docker compose logs tunnel`, and put it in `PUBLIC_URL`. The address changes each time the tunnel restarts.

### Real-database tests (inside Docker)

```
docker compose exec db psql -U rilla -d postgres -c "CREATE DATABASE rilla_test"
docker compose exec db psql -U rilla -d rilla_test -c "CREATE EXTENSION IF NOT EXISTS postgis" -c "CREATE EXTENSION IF NOT EXISTS vector"
docker compose --profile test run --rm tests
```

### Command line (no chat app needed)

```
docker compose exec api python -m app.cli read "https://www.youtube.com/shorts/..."
docker compose exec api python -m app.cli read /data/some_video.mp4 --no-llm     # perception only, no API key needed
docker compose exec api python -m app.cli capture 12      # save processed document 12 as a draft eval case
docker compose exec api python -m app.cli eval --save     # precision, recall, F1, grounded rate, Brier, ECE
```

See `eval/README.md`. Synthetic cases only prove the harness works and are never counted. UI smoke test: `npm i jsdom && node web/test/ui_smoke.js`.
