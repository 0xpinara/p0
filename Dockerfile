# Multi-stage container for p0 Space Race Ground Segment (Azure Container Apps)
# Runs single-replica (--min-replicas 1 --max-replicas 1) with persistent SQLite WAL volume
# and exposes read-only /status, /health, and /dashboard on port 8080.
FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev

ENV P0_DB_PATH=/data/p0_ground.sqlite3 \
    P0_STOP_BUILD_AFTER_TICK=6200 \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"

# Starts the read-only /status & /dashboard server alongside the autonomous control daemon.
# Secrets (SPACERACE_API_TOKEN, ANTHROPIC_API_KEY) are injected via Azure Container Apps secrets.
CMD ["sh", "-c", "uv run --frozen p0 status --host 0.0.0.0 --port 8080 & exec uv run --frozen p0 run --live --interval 7.0"]
