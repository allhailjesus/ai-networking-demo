#!/usr/bin/env bash
# One-time Codex sign-in with the ChatGPT/Codex subscription.
# Run on the server as root:  sudo bash deploy/codex-login.sh
# It prints a web link and a code. Open the link on your phone and enter the code.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/ai-networking}"
SERVICE_USER="${SERVICE_USER:-anet}"
CODEX_HOME="${CODEX_HOME:-$APP_DIR/codex_home}"

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo bash deploy/codex-login.sh" >&2
  exit 1
fi
if ! command -v codex >/dev/null 2>&1; then
  echo "Codex CLI is not installed. Run: sudo bash deploy/install.sh" >&2
  exit 1
fi

mkdir -p "$CODEX_HOME"
chown -R "$SERVICE_USER:$SERVICE_USER" "$CODEX_HOME"
chmod 700 "$CODEX_HOME"

echo "Starting Codex device sign-in. Open the link below on your phone and enter the code."
echo
sudo -u "$SERVICE_USER" env CODEX_HOME="$CODEX_HOME" HOME="/home/$SERVICE_USER" codex login --device-auth

echo
if sudo -u "$SERVICE_USER" env CODEX_HOME="$CODEX_HOME" HOME="/home/$SERVICE_USER" codex login status >/dev/null 2>&1; then
  echo "Codex is signed in for the service user '$SERVICE_USER' (login stored in $CODEX_HOME)."
else
  echo "Sign-in did not complete. Run this script again when you are ready."
fi
