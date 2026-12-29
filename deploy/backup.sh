#!/usr/bin/env bash
# Manual backup on the server. The app also runs a daily backup task itself.
set -euo pipefail
APP_DIR="${APP_DIR:-/opt/ai-networking}"
sudo -u "${SERVICE_USER:-anet}" "$APP_DIR/.venv/bin/python" -m app.manage backup \
  || (cd "$APP_DIR" && "$APP_DIR/.venv/bin/python" -m app.manage backup)
