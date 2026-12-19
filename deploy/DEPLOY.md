# Putting Rila Live on the internet, free, no card

Two free accounts: **Neon** for Postgres and **Hugging Face** for the container. Roughly 45 minutes.

The Space sleeps when idle and its disk is wiped on restart, which is why the database has to be
external. Nothing below needs a credit card.

## 1. Database (Neon)

1. Sign up at neon.tech, create a project in the region closest to you.
2. Copy the connection string. It looks like
   `postgresql://user:password@ep-xxx.region.aws.neon.tech/neondb?sslmode=require`.
3. In the Neon SQL editor, turn on the two extensions the app needs:

   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   CREATE EXTENSION IF NOT EXISTS postgis;
   ```

   If `postgis` is refused on the free plan, the app still runs: distance falls back to Python and
   only the map's radius queries get slower. `vector` is the one that matters for search.

## 2. Check the image before you push

A Hugging Face build takes 10-15 minutes and tells you very little when it fails. Build the same
image locally first:

```
.\scripts\test-space.ps1
```

It builds `deploy/space/Dockerfile`, runs it against a throwaway SQLite database, and checks that
`/api/health`, `/live`, `/api/ask`, `/api/digest` and `/api/live` all answer. If that passes, the
Space will build.

## 3. Space (Hugging Face)

1. huggingface.co → New Space → **Docker** SDK → blank template → private or public.
2. Assemble and push the Space repo in one command:

   ```
   .\scripts\make-space.ps1 -Remote https://huggingface.co/spaces/<user>/<space>
   ```

   It builds a sibling folder `..\rila-space` with only what the Space runs (app, web, migrations,
   the Space Dockerfile and README), strips `__pycache__`, refuses to carry `.env` or `cookies/`,
   commits, and pushes. Git will ask for your username and an access token with **write** scope,
   from huggingface.co → Settings → Access Tokens.

   Run the same command after any change to redeploy.
3. Space → Settings → **Variables and secrets**, add as *secrets*:

   | Name | Value |
   |---|---|
   | `DATABASE_URL` | the Neon string from step 1 |
   | `GROQ_API_KEY` | your Groq key |
   | `PUBLIC_URL` | `https://<user>-<space>.hf.space` |
   | `INVITE_CODE` | any string, to keep private-map signups closed |
   | `METRICS_TOKEN` | any string, so `/api/metrics` is not open |

   Do not add `BOT_TOKEN` unless you want the Telegram bot running there too.
4. Push. The first build takes 10–15 minutes, mostly the apt and pip layers.

## 4. Check it

```
.\scripts\check-space.ps1 -Url https://<user>-<space>.hf.space
```

It probes every endpoint and tells you specifically what is wrong, including the common case of a
Space that works but has an empty corpus. Then open `https://<user>-<space>.hf.space/live`.

## 5. Fill the corpus

An empty corpus makes the page look broken, so seed it before sharing the link:

```
# point a local run at the hosted database, then seed it
$env:DATABASE_URL = "<your Neon connection string>"

# demo claims, clearly marked as invented in app/live/seed.py
python -m app.cli link "jay"
python -m app.cli live-demo "jay"

# real videos, found automatically
python -m app.cli live-discover "traffic Bengaluru" --queue
python -m app.cli live-watch add "flooding" --place Bengaluru --every 60

# or a list of links you chose yourself, one per line
python -m app.cli batch eval/links.txt
```

The Space runs its own worker, so a watch created against the hosted database keeps the corpus
fresh without your laptop being on — as long as the Space is awake. A sleeping free Space runs
nothing, so for a demo, seed it before you share the link.

Ingestion is the slow part — roughly a minute or two per clip on CPU, mostly Whisper. Run a batch
overnight against the Neon database (set `DATABASE_URL` locally to the Neon string) and the hosted
Space will serve whatever that batch produced.

## Known limits of the free tier

- The Space sleeps after inactivity; the first request after a sleep takes ~30 s to wake.
- One container means one worker, so submissions queue behind each other.
- `/tmp` is wiped on restart. Uploads and model caches are disposable by design; the claims are in Neon.
- Free Neon suspends an idle database; the first query after that pays a few seconds of wake-up.
