#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

LOCK_FILE="/tmp/meridian-auto-update.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "[meridian-updater] Another update is already running; skipping."
  exit 0
fi

BRANCH="${MERIDIAN_UPDATE_BRANCH:-main}"
SERVICE_NAME="${MERIDIAN_SERVICE_NAME:-meridian.service}"
PORT="${MERIDIAN_PORT:-8000}"

git fetch origin "$BRANCH" --quiet
LOCAL_SHA="$(git rev-parse HEAD)"
REMOTE_SHA="$(git rev-parse "origin/$BRANCH")"

if [[ "$LOCAL_SHA" == "$REMOTE_SHA" ]]; then
  exit 0
fi

echo "[meridian-updater] Update found: ${LOCAL_SHA:0:7} -> ${REMOTE_SHA:0:7}"
PREV_SHA="$LOCAL_SHA"
CHANGED_FILES="$(git diff --name-only "$PREV_SHA" "$REMOTE_SHA")"

rebuild_state() {
  local target_changed="$1"
  if [[ ! -x "$ROOT_DIR/.venv/bin/python3" ]]; then
    python3 -m venv "$ROOT_DIR/.venv"
    "$ROOT_DIR/.venv/bin/pip" install --upgrade pip
    "$ROOT_DIR/.venv/bin/pip" install -r "$ROOT_DIR/requirements.txt" setuptools wheel
    "$ROOT_DIR/.venv/bin/pip" install --no-build-isolation --no-deps -e "$ROOT_DIR"
  elif echo "$target_changed" | grep -qE '^(requirements\.txt|pyproject\.toml)$'; then
    echo "[meridian-updater] Updating Python dependencies..."
    "$ROOT_DIR/.venv/bin/pip" install -r "$ROOT_DIR/requirements.txt" setuptools wheel
    "$ROOT_DIR/.venv/bin/pip" install --no-build-isolation --no-deps -e "$ROOT_DIR"
  fi

  if echo "$target_changed" | grep -q '^frontend/' || [[ ! -f "$ROOT_DIR/frontend/dist/index.html" ]]; then
    echo "[meridian-updater] Rebuilding frontend bundle..."
    (cd "$ROOT_DIR/frontend" && npm ci --no-audit --no-fund && npm run build)
  fi

  PYTHONPATH="$ROOT_DIR/backend" "$ROOT_DIR/.venv/bin/python3" -c "import meridian.api"
}

rollback() {
  echo "[meridian-updater] ERROR: healthcheck or build failed! Rolling back to ${PREV_SHA:0:7}..." >&2
  git reset --hard "$PREV_SHA"
  rebuild_state "$CHANGED_FILES" || true
  if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files "$SERVICE_NAME" 2>/dev/null | grep -q "$SERVICE_NAME"; then
    systemctl restart "$SERVICE_NAME" || true
  fi
  exit 1
}

if ! git merge --ff-only "origin/$BRANCH"; then
  git reset --hard "origin/$BRANCH"
fi

if ! rebuild_state "$CHANGED_FILES"; then
  rollback
fi

if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files "$SERVICE_NAME" 2>/dev/null | grep -q "$SERVICE_NAME"; then
  echo "[meridian-updater] Restarting $SERVICE_NAME..."
  systemctl restart "$SERVICE_NAME"

  healthy=0
  for _ in $(seq 1 20); do
    if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
      healthy=1
      break
    fi
    sleep 1
  done

  if [[ "$healthy" -ne 1 ]]; then
    rollback
  fi
fi

echo "[meridian-updater] Successfully updated to ${REMOTE_SHA:0:7}"
