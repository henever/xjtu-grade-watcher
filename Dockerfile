# syntax=docker/dockerfile:1

# ==========================================================
# Build target 1: `hybrid` (default)
#   Includes silent headless Chromium via official Playwright image
#   for automatic login fallback + pure HTTP JSON polling.
# Build target 2: `http`
#   Ultra-lightweight pure-HTTP image (zero browser dependencies).
# ==========================================================

FROM python:3.12-slim AS http

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && useradd -m -u 1000 watcher \
    && mkdir -p /app/data \
    && chown -R watcher:watcher /app

USER watcher
VOLUME ["/app/data"]
ENTRYPOINT ["xjtu-grade-watcher"]
CMD ["run"]


FROM mcr.microsoft.com/playwright/python:v1.49.0-noble AS hybrid

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir ".[playwright]" \
    && mkdir -p /app/data \
    && chown -R pwuser:pwuser /app

USER pwuser
VOLUME ["/app/data"]
ENTRYPOINT ["xjtu-grade-watcher"]
CMD ["run"]
