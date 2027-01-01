# Stage 1: Build lightweight static frontend bundle on native build host (platform-independent static assets)
FROM --platform=$BUILDPLATFORM node:22-slim AS frontend-builder

ARG NPM_REGISTRY=""

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
    && (npm ci || npm install)
COPY frontend/ ./
RUN npm run build

# Stage 2: Minimal Python + user-space libusb runtime hosting both API and static SPA
FROM python:3.11-slim

ARG PIP_INDEX_URL=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CELLHUB_HOST=0.0.0.0 \
    CELLHUB_PORT=8000 \
    CELLHUB_DB_PATH=/app/data/cellhub.db \
    CELLHUB_STATIC_DIR=/app/static

WORKDIR /app

# Install user-space libusb runtime (no host /dev/ttyUSB* or /dev/snd drivers required)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libusb-1.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY backend /app/backend
RUN PIP_ARGS="--no-cache-dir" \
    && if [ -n "$PIP_INDEX_URL" ]; then PIP_ARGS="$PIP_ARGS -i $PIP_INDEX_URL"; fi \
    && pip install $PIP_ARGS --upgrade pip \
    && pip install $PIP_ARGS /app/backend

COPY --from=frontend-builder /build/frontend/dist /app/static
COPY scripts/cli_probe.py /app/scripts/cli_probe.py
RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "cellhub.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
