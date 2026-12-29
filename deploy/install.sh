#!/usr/bin/env bash
# Install the AI Networking system as a systemd service on Ubuntu/Debian.
# Also installs Node.js and the Codex CLI so the owner can sign in with the
# ChatGPT/Codex subscription (no API key).
# Run from the repository root:  sudo bash deploy/install.sh
set -euo pipefail

APP_DIR="/opt/ai-networking"
SERVICE_USER="anet"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo bash deploy/install.sh" >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends python3 python3-venv python3-pip sqlite3 curl ca-certificates git gnupg

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "/home/$SERVICE_USER" --shell /usr/sbin/nologin "$SERVICE_USER"
fi

mkdir -p "$APP_DIR"
# Copy the project (without local secrets, databases or virtualenvs).
if [[ "$REPO_DIR" != "$APP_DIR" ]]; then
  rm -rf "$APP_DIR/app"
  cp -r "$REPO_DIR/app" "$APP_DIR/app"
  cp "$REPO_DIR/requirements.txt" "$APP_DIR/requirements.txt"
  cp -r "$REPO_DIR/deploy" "$APP_DIR/deploy"
fi
mkdir -p "$APP_DIR/data" "$APP_DIR/codex_home"

if [[ ! -d "$APP_DIR/.venv" ]]; then
  python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# --- Codex CLI (uses the existing ChatGPT/Codex sign-in, no API key) --------
if ! command -v node >/dev/null 2>&1; then
  echo "Installing Node.js 22..."
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y --no-install-recommends nodejs
fi
if ! command -v codex >/dev/null 2>&1; then
  echo "Installing the Codex CLI..."
  npm install -g @openai/codex
fi
CODEX_BIN="$(command -v codex || true)"
echo "Codex CLI: ${CODEX_BIN:-not found} ($(codex --version 2>/dev/null || echo 'version unknown'))"

if [[ ! -f "$APP_DIR/.env" ]]; then
  SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
  cat > "$APP_DIR/.env" <<EOF
NETWORK_DATA_DIR=$APP_DIR/data
NETWORK_SECRET_KEY=$SECRET
NETWORK_CODEX_PROVIDER=auto
NETWORK_CODEX_MODEL=gpt-6.1-terra
NETWORK_CODEX_BIN=${CODEX_BIN:-codex}
CODEX_HOME=$APP_DIR/codex_home
NETWORK_PLATFORM_MODE=mock
NETWORK_COOKIE_SECURE=0
# Set this after you create the HTTPS tunnel:
# NETWORK_PUBLIC_URL=https://your-hostname
EOF
  echo "Created $APP_DIR/.env with a random secret key."
else
  grep -q '^CODEX_HOME=' "$APP_DIR/.env" || echo "CODEX_HOME=$APP_DIR/codex_home" >> "$APP_DIR/.env"
  grep -q '^NETWORK_CODEX_BIN=' "$APP_DIR/.env" || echo "NETWORK_CODEX_BIN=${CODEX_BIN:-codex}" >> "$APP_DIR/.env"
fi

chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"
chmod 600 "$APP_DIR/.env"
chmod 700 "$APP_DIR/data" "$APP_DIR/codex_home"

install -m 644 "$REPO_DIR/deploy/networking.service" /etc/systemd/system/ai-networking.service
chmod +x "$APP_DIR/deploy/"*.sh 2>/dev/null || true
systemctl daemon-reload
systemctl enable --now ai-networking.service
sleep 2
systemctl --no-pager --full status ai-networking.service | head -12 || true
curl -fsS http://127.0.0.1:8000/healthz && echo

cat <<EOF

Installed. Next steps:
  1. Create your dashboard login:
       sudo -u $SERVICE_USER $APP_DIR/.venv/bin/python -m app.manage create-admin --username owner --password '<long password>'
  2. Sign Codex in to your ChatGPT account (one-time, open the link on your phone):
       sudo bash $APP_DIR/deploy/codex-login.sh
  3. Test Codex (optional):
       sudo bash $APP_DIR/deploy/codex-test.sh
  4. Expose the dashboard to your phone with an HTTPS tunnel (see docs/DEPLOYMENT.md), then set
     NETWORK_PUBLIC_URL and NETWORK_COOKIE_SECURE=1 in $APP_DIR/.env and run:
       sudo systemctl restart ai-networking
  5. Open the dashboard on your phone. Overview should say "Codex CLI installed / signed in: yes / yes"
     and "Codex provider: codex_cli". Review Settings.
EOF
