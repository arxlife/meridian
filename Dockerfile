# Stage 1: Build React / TypeScript / Vite Terminal UI
FROM node:22-slim AS frontend-builder
WORKDIR /build
COPY frontend/package*.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: Meridian Python FastAPI + Quantitative Engine Runtime
FROM python:3.12-slim
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt pyproject.toml README.md meridian-cli ./
RUN pip install --no-cache-dir -r requirements.txt setuptools wheel

COPY backend/ ./backend/
COPY --from=frontend-builder /build/dist ./frontend/dist

RUN pip install --no-cache-dir --no-build-isolation --no-deps . \
    && chmod +x /app/meridian-cli \
    && ln -sf /app/meridian-cli /usr/local/bin/meridian-cli \
    && useradd -m -u 10001 meridian \
    && mkdir -p /data \
    && chown -R meridian:meridian /app /data

USER meridian

ARG MERIDIAN_GIT_SHA=dev
ARG MERIDIAN_BUILD_TIME=""

ENV MERIDIAN_HOST=0.0.0.0 \
    MERIDIAN_PORT=8000 \
    MERIDIAN_DATA_DIR=/data \
    MERIDIAN_GIT_SHA=${MERIDIAN_GIT_SHA} \
    MERIDIAN_BUILD_TIME=${MERIDIAN_BUILD_TIME} \
    PYTHONPATH=/app/backend \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "meridian.api:app", "--host", "0.0.0.0", "--port", "8000"]
