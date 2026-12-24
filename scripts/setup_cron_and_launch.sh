#!/usr/bin/env bash
set -euo pipefail
export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "=== [1/5] Verifying all 4 openshell-prover boundary proofs ==="
bash "${REPO_DIR}/scripts/verify_prover.sh"

echo ""
echo "=== [2/5] Rebuilding sandbox & launching Cyberpunk Command Deck (:8095) ==="
bash "${REPO_DIR}/scripts/rebuild_sandbox.sh"

echo ""
echo "=== [3/5] Seeding initial tracked state inside pierre-mailroom ==="
openshell sandbox exec pierre-mailroom -- mailroom-cli triage \
  --priorities /mailroom/config/priorities.yaml \
  --sources /mailroom/config/sources.yaml \
  --output-dir /mailroom/reports

echo ""
echo "=== [4/5] Starting OpenClaw Gateway (:18789) if not already listening ==="
if ! curl -sf http://127.0.0.1:18789/ >/dev/null 2>&1; then
  setsid openclaw gateway --port 18789 --bind loopback >/tmp/openclaw_gateway.log 2>&1 < /dev/null &
  for _ in $(seq 1 15); do
    curl -sf http://127.0.0.1:18789/ >/dev/null 2>&1 && break
    sleep 1
  done
fi
echo "OpenClaw Chat UI -> http://127.0.0.1:18789/"

echo ""
echo "=== [5/5] Registering OpenClaw nightly cron (pierre-nightly-brief @ 20:00 daily) ==="
if ! openclaw cron list --json 2>/dev/null | grep -q "pierre-nightly-brief"; then
  openclaw cron add \
    --name pierre-nightly-brief \
    --display-name "Pierre Nightly Giveaway Brief" \
    --cron "0 20 * * *" \
    --session "session:pierre-daily-brief-v3" \
    --message "Run today's daily mailroom brief with mailroom-cli check and mailroom-cli triage, then post the Priority 1-5 Approved Naughty Pile vs Coal Pile summary." || true
fi
openclaw cron list --json || true

echo ""
echo "=== Live Command Deck /api/state check ==="
curl -fsS http://127.0.0.1:8095/api/state | python3 -c "import sys,json; d=json.load(sys.stdin); print(json.dumps({k: (len(v) if isinstance(v,list) else v) for k,v in d.items()}, indent=2))"
