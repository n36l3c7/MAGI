FROM docker.io/library/python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

# OCR for scanned PDFs (read by the isolated extraction worker), and pg_dump and
# pg_restore for backups (same major version as the database server).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-ita tesseract-ocr-eng poppler-utils \
        postgresql-client-17 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
RUN uv sync --locked --no-dev

# No model is baked in: it is downloaded into /data/models on first indexing.
RUN useradd --system --create-home --uid 1000 magi \
    && mkdir -p /data/models \
    && chown -R magi /app /data
USER magi

ENV PATH="/app/.venv/bin:$PATH" MAGI_DATA_DIR=/data MAGI_MODEL_CACHE_DIR=/data/models \
    HF_HUB_DISABLE_TELEMETRY=1

EXPOSE 8000
# Live event streams never end on their own: bound the wait for open connections, then
# the application shutdown leaves running answers to be resumed and closes the streams, in
# another 10 s (STOP_WAIT_SECONDS). stop_grace_period in compose.yaml covers both.
CMD ["uvicorn", "magi.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--timeout-graceful-shutdown", "10"]
