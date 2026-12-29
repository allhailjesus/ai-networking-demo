#!/usr/bin/env bash
# Install the AI Networking system as a systemd service on Ubuntu/Debian.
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
apt-get install -y --no-install-recommends python3 python3-venv python3-pip sqlite3 curl ca-certificates git

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "/home/$SERVICE_USER" --shell /usr/sbin/nologin "$SERVICE_USER"
fi

mkdir -p "$APP_DIR"
# Copy the project (without local secrets, databases or virtualenvs).
if [[ "$REPO_DIR" != "$APP_DIR" ]]; then
  rm -rf "$APP_DIR/app"
  cp -r "$REPO_DIR/app" "$APP_DIR/app"
  cp "$REPO_DIR/requirements.txt" "$APP_DIR/requirements.txt"
fi
mkdir -p "$APP_DIR/data" "$APP_DIR/codex_home"

if [[ ! -d "$APP_DIR/.venv" ]]; then
  python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

if [[ ! -f "$APP_DIR/.env" ]]; then
  SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
  cat > "$APP_DIR/.env" <<EOF
NETWORK_DATA_DIR=$APP_DIR/data
NETWORK_SECRET_KEY=$SECRET
NETWORK_CODEX_PROVIDER=auto
NETWORK_CODEX_MODEL=gpt-6.1-terra
NETWORK_PLATFORM_MODE=mock
NETWORK_COOKIE_SECURE=0
CODEX_HOME=$APP_DIR/codex_home
# Set this after you create the HTTPS tunnel:
# NETWORK_PUBLIC_URL=https://your-hostname
EOF
  echo "Created $APP_DIR/.env with a random secret key."
fi

chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"
chmod 600 "$APP_DIR/.env"
chmod 700 "$APP_DIR/data" "$APP_DIR/codex_home"

install -m 644 "$REPO_DIR/deploy/networking.service" /etc/systemd/system/ai-networking.service
systemctl daemon-reload
systemctl enable --now ai-networking.service
sleep 2
systemctl --no-pager --full status ai-networking.service | head -12 || true
curl -fsS http://127.0.0.1:8000/healthz && echo

cat <<EOF

Installed. Next steps:
  1. Create your dashboard login:
       sudo -u $SERVICE_USER $APP_DIR/.venv/bin/python -m app.manage create-admin --username owner --password '<long password>'
  2. Expose it to your phone with an HTTPS tunnel (see docs/DEPLOYMENT.md), then set
     NETWORK_PUBLIC_URL and NETWORK_COOKIE_SECURE=1 in $APP_DIR/.env and run:
       sudo systemctl restart ai-networking
  3. Install and sign in to the Codex CLI (docs/DEPLOYMENT.md, step 5).
  4. Open the dashboard on your phone and review Settings.
EOF
