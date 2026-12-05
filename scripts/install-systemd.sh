#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_USER="${1:-${SUDO_USER:-$(id -un)}}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root or via sudo: sudo ./scripts/install-systemd.sh [user]" >&2
  exit 1
fi

chmod +x "$ROOT_DIR/scripts/auto-update.sh" "$ROOT_DIR/start.sh" "$ROOT_DIR/meridian-cli"

sed -e "s|__MERIDIAN_DIR__|$ROOT_DIR|g" -e "s|__MERIDIAN_USER__|$TARGET_USER|g" \
  "$ROOT_DIR/deploy/meridian.service" > /etc/systemd/system/meridian.service

sed -e "s|__MERIDIAN_DIR__|$ROOT_DIR|g" -e "s|__MERIDIAN_USER__|root|g" \
  "$ROOT_DIR/deploy/meridian-updater.service" > /etc/systemd/system/meridian-updater.service

cp "$ROOT_DIR/deploy/meridian-updater.timer" /etc/systemd/system/meridian-updater.timer

systemctl daemon-reload
systemctl enable --now meridian.service
systemctl enable --now meridian-updater.timer

echo "[meridian] Installed and enabled meridian.service and meridian-updater.timer (2m GitHub sync)."
