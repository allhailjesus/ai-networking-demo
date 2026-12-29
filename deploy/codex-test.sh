#!/usr/bin/env bash
# Check that the service user can run Codex with the chosen model and that the
# answer is valid. Run on the server:  sudo bash deploy/codex-test.sh [model]
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/ai-networking}"
SERVICE_USER="${SERVICE_USER:-anet}"
CODEX_HOME="${CODEX_HOME:-$APP_DIR/codex_home}"
MODEL="${1:-gpt-6.1-terra}"

echo "Testing Codex CLI as user '$SERVICE_USER' with model '$MODEL'..."
set +e
OUT="$(sudo -u "$SERVICE_USER" env CODEX_HOME="$CODEX_HOME" HOME="/home/$SERVICE_USER" \
  codex exec --skip-git-repo-check --sandbox read-only --color never --model "$MODEL" - \
  <<'PROMPT' 2>&1
Reply with only this JSON object and nothing else: {"ok": true, "model": "<the model you are running as>"}
PROMPT
)"
RC=$?
set -e

echo "$OUT" | tail -20
echo
if [[ $RC -ne 0 ]]; then
  echo "FAILED (exit $RC)."
  echo "Common causes: not signed in yet (run sudo bash deploy/codex-login.sh), or this model is not"
  echo "available on your plan. In that case pick another model in Dashboard -> Settings -> Model."
  exit 1
fi
if echo "$OUT" | grep -q '"ok"'; then
  echo "OK: Codex answered with JSON on model $MODEL."
else
  echo "Codex ran, but the answer did not contain the expected JSON. Read the output above."
  exit 2
fi
