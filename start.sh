#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

usage() {
  cat <<'EOF'
Usage: ./start.sh [MODE]

Modes:
  (default)           Build frontend if needed and serve API + Terminal UI on port 8000
  --dev               Start FastAPI (--reload) on :8000 and Vite dev server on :5173
  --headless          Start API-only autonomous engine without UI (MERIDIAN_HEADLESS=1)
  --docker            Build and run default terminal service via docker compose
  --docker-headless   Build and run headless autonomous service via docker compose --profile headless
  --help, -h          Show this help message
EOF
}

if [[ -f "$ROOT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

ensure_venv() {
  if [[ ! -x "$ROOT_DIR/.venv/bin/python3" ]]; then
    echo "[meridian] Creating Python virtual environment..."
    python3 -m venv "$ROOT_DIR/.venv"
    "$ROOT_DIR/.venv/bin/pip" install --upgrade pip
    "$ROOT_DIR/.venv/bin/pip" install -r "$ROOT_DIR/requirements.txt" setuptools wheel
    "$ROOT_DIR/.venv/bin/pip" install --no-build-isolation --no-deps -e "$ROOT_DIR"
  fi
}

ensure_frontend_build() {
  if [[ ! -d "$ROOT_DIR/frontend/node_modules" ]]; then
    echo "[meridian] Installing frontend dependencies..."
    (cd "$ROOT_DIR/frontend" && npm install)
  fi
  if [[ ! -f "$ROOT_DIR/frontend/dist/index.html" ]]; then
    echo "[meridian] Building frontend bundle..."
    (cd "$ROOT_DIR/frontend" && npm run build)
  fi
}

MODE="${1:-default}"
HOST="${MERIDIAN_HOST:-0.0.0.0}"
PORT="${MERIDIAN_PORT:-8000}"
export PYTHONUNBUFFERED=1

case "$MODE" in
  --help|-h)
    usage
    exit 0
    ;;
  --docker)
    exec docker compose up --build -d meridian
    ;;
  --docker-headless)
    exec docker compose --profile headless up --build -d meridian-headless
    ;;
  --headless)
    ensure_venv
    export MERIDIAN_HEADLESS=1
    export MERIDIAN_AUTONOMOUS="${MERIDIAN_AUTONOMOUS:-1}"
    export PYTHONPATH="$ROOT_DIR/backend${PYTHONPATH:+:$PYTHONPATH}"
    echo "[meridian] Starting headless autonomous engine on ${HOST}:${PORT}"
    exec "$ROOT_DIR/.venv/bin/uvicorn" meridian.api:app --host "$HOST" --port "$PORT"
    ;;
  --dev)
    ensure_venv
    if [[ ! -d "$ROOT_DIR/frontend/node_modules" ]]; then
      (cd "$ROOT_DIR/frontend" && npm install)
    fi
    export PYTHONPATH="$ROOT_DIR/backend${PYTHONPATH:+:$PYTHONPATH}"
    export MERIDIAN_HEADLESS=0
    echo "[meridian] Starting dev API (:8000) and Vite UI (:5173)..."
    "$ROOT_DIR/.venv/bin/uvicorn" meridian.api:app --host "$HOST" --port "$PORT" --reload &
    API_PID=$!
    cleanup() {
      kill "$API_PID" 2>/dev/null || true
    }
    trap cleanup EXIT INT TERM
    (cd "$ROOT_DIR/frontend" && npm run dev)
    ;;
  default)
    ensure_venv
    ensure_frontend_build
    export PYTHONPATH="$ROOT_DIR/backend${PYTHONPATH:+:$PYTHONPATH}"
    export MERIDIAN_HEADLESS="${MERIDIAN_HEADLESS:-0}"
    echo "[meridian] Starting Meridian Terminal on http://${HOST}:${PORT}"
    exec "$ROOT_DIR/.venv/bin/uvicorn" meridian.api:app --host "$HOST" --port "$PORT"
    ;;
  *)
    echo "Unknown mode: $MODE" >&2
    usage
    exit 1
    ;;
esac
