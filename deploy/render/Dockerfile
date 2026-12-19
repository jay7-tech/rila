# Render free web service: 512 MB RAM, 0.1 CPU, no credit card, sleeps after 15 minutes idle.
#
# This image serves ONLY. No Whisper, no Tesseract, no ffmpeg, no worker: those need far more memory
# than the free tier has, and they are not needed to answer questions. Ingestion runs on a machine
# you control (your laptop, via docker compose) and writes to the same Neon database this reads from.
#
# What that costs: a video submitted through the hosted page is queued but never processed until a
# worker runs somewhere. The page says so rather than pretending otherwise.
FROM python:3.11-slim

# libpq5 only. Everything else in the full image exists for perception, which does not run here.
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# A serving-only dependency set. fastembed, faster-whisper and yt-dlp are deliberately absent: they
# pull in torch/onnxruntime and would not fit in 512 MB.
COPY deploy/render/requirements-serve.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app
COPY web ./web

ENV PYTHONUNBUFFERED=1 \
    LOG_FORMAT=json \
    RUN_MIGRATIONS=0 \
    WATCH_INTERVAL_SECONDS=0 \
    UPLOADS_DIR=/tmp/uploads \
    PORT=10000
RUN mkdir -p /tmp/uploads

EXPOSE 10000
# "api" only. The worker is not started: see the note at the top.
CMD ["python", "-m", "app.main", "api"]
