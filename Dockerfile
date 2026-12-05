# syntax=docker/dockerfile:1
FROM python:3.12-slim

LABEL org.opencontainers.image.title="thesis-watcher" \
      org.opencontainers.image.description="24/7 investment thesis monitoring" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# curl is only needed if you prefer an HTTP-style healthcheck; tzdata gives the
# container real local time so the daily summary fires at the right hour.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Dependencies first so code changes do not invalidate the layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY config/ ./config/

# Run as a non-root user. The mounted volumes are chowned to match.
RUN useradd --create-home --uid 10001 watcher \
 && mkdir -p /app/data /app/logs \
 && chown -R watcher:watcher /app
USER watcher

# Fails the container if no scan has succeeded within twice the stale-scan
# threshold. start-period covers the first cold start.
HEALTHCHECK --interval=120s --timeout=20s --start-period=180s --retries=3 \
  CMD python -m app.main --healthcheck || exit 1

CMD ["python", "-m", "app.main"]
