# Hugging Face Space (Docker SDK). Same image as docker-compose, with three differences a Space needs:
#   * it listens on 7860, the only port a Space exposes
#   * writable paths live under /tmp, because a Space filesystem is read-only apart from /tmp and /data
#   * it runs the "all" role, so API and worker share one container (a Space runs one container)
# The database is external (Neon): a free Space has no persistent Postgres and its disk is wiped on
# restart, so DATABASE_URL must point somewhere real or every claim disappears on the next sleep.
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libpq5 tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin tesseract-ocr-kan \
        tesseract-ocr-tam tesseract-ocr-tel \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app
COPY web ./web

# A Space runs as a non-root user with only /tmp writable, and HOME is not writable either, so every
# cache has to be redirected or the embedding model fails to download at boot.
ENV PYTHONUNBUFFERED=1 \
    HF_HOME=/tmp/hf \
    FASTEMBED_CACHE_PATH=/tmp/fastembed \
    XDG_CACHE_HOME=/tmp/cache \
    UPLOADS_DIR=/tmp/uploads \
    PORT=7860 \
    LOG_FORMAT=json \
    WORKER_CONCURRENCY=1
RUN mkdir -p /tmp/hf /tmp/fastembed /tmp/uploads && chmod -R 777 /tmp

EXPOSE 7860
# "all" runs migrations, the API and the worker in one process.
CMD ["python", "-m", "app.main", "all"]
