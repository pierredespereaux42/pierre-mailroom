#!/usr/bin/env bash
# Switch Pierre Despereaux's Mailroom cleanly between Offline Mock Demo (`mock`)
# and Real Dedicated Giveaway Gmail + Live Internet Feeds (`live`).
# Updates OpenShell policy, recreates sandbox cleanly in background, resets stale OpenClaw
# session sandboxes, reloads OpenClaw gateway (:18789), and restarts Command Deck (:8095).

set -euo pipefail

MODE="${1:-}"
if [[ "${MODE}" != "mock" && "${MODE}" != "live" ]]; then
  echo "Usage: bash scripts/switch_mode.sh <mock|live>" >&2
  exit 2
fi

export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANDBOX_NAME="${SANDBOX_NAME:-pierre-mailroom}"
POLICY_DEST_DIR="${HOME}/.config/openshell/policies"
STATE_DIR="${HOME}/.local/state/openshell"
mkdir -p "${POLICY_DEST_DIR}" "${STATE_DIR}"

if [[ "${MODE}" == "live" ]]; then
  POLICY_FILE="mailroom-gmail-policy.yaml"
  GMAIL_URL="https://gmail.googleapis.com"
  FEEDS_MODE="live"
else
  POLICY_FILE="mailroom-policy.yaml"
  GMAIL_URL="http://host.openshell.internal:8090"
  FEEDS_MODE="mock"
fi

echo "=== [1/5] Proving policy boundary via openshell-prover ==="
bash "${REPO_DIR}/scripts/verify_prover.sh"
cp -f "${REPO_DIR}/policies/${POLICY_FILE}" "${POLICY_DEST_DIR}/${POLICY_FILE}"
chmod 600 "${POLICY_DEST_DIR}/${POLICY_FILE}"

if [[ "${MODE}" == "live" ]]; then
  if ! openshell provider list 2>/dev/null | grep -q "mailroom-gmail"; then
    echo "ERROR: OpenShell provider 'mailroom-gmail' not found. Run docs/GMAIL_SETUP.md Steps 1-3 first." >&2
    exit 1
  fi
fi

echo "=== [2/5] Updating ~/.openclaw/openclaw.json for ${MODE^^} mode ==="
OC_CFG="${HOME}/.openclaw/openclaw.json"
if [[ -f "${OC_CFG}" ]]; then
  python3 - "${OC_CFG}" "${POLICY_DEST_DIR}/${POLICY_FILE}" "${GMAIL_URL}" "${FEEDS_MODE}" <<'PY'
import json, sys
from pathlib import Path
cfg_path, pol_path, gmail_url, feeds_mode = sys.argv[1:5]
data = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
data.setdefault("plugins", {}).setdefault("entries", {}).setdefault("openshell", {}).setdefault("config", {})["policy"] = pol_path
skill_env = data.setdefault("skills", {}).setdefault("entries", {}).setdefault("pierre-mailroom", {}).setdefault("env", {})
skill_env["MAILROOM_GMAIL_BASE_URL"] = gmail_url
skill_env["MAILROOM_FEEDS_MODE"] = feeds_mode
Path(cfg_path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"Updated {cfg_path} -> policy={pol_path}, feeds_mode={feeds_mode}")
PY
fi

echo "=== [3/5] Recreating OpenShell sandbox '${SANDBOX_NAME}' & clearing stale OpenClaw session sandboxes ==="
openshell sandbox delete "${SANDBOX_NAME}" >/dev/null 2>&1 || true
for sb in $(openshell sandbox list 2>/dev/null | awk 'NR>1 && $1 ~ /^openclaw-/ {print $1}'); do
  openshell sandbox delete "${sb}" >/dev/null 2>&1 || true
done
nohup openshell sandbox create \
  --from pierre-mailroom:latest \
  --name "${SANDBOX_NAME}" \
  --policy "${POLICY_DEST_DIR}/${POLICY_FILE}" \
  --provider mailroom-gmail \
  --no-auto-providers \
  --no-tty \
  -- sleep infinity \
  >"${STATE_DIR}/sandbox-create.log" 2>&1 < /dev/null &

for _ in $(seq 1 25); do
  if openshell sandbox list 2>/dev/null | grep -E "^${SANDBOX_NAME}[[:space:]].*Ready" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
openshell sandbox list | grep "${SANDBOX_NAME}" || { echo "Sandbox failed to reach Ready; see ${STATE_DIR}/sandbox-create.log" >&2; exit 1; }

echo "=== [4/5] Reloading OpenClaw Gateway (:18789) so new policy & skill env take effect ==="
pkill -f "openclaw gateway" >/dev/null 2>&1 || true
sleep 1
if command -v openclaw >/dev/null 2>&1; then
  nohup openclaw gateway --port 18789 --bind loopback \
    >"${STATE_DIR}/openclaw-gateway.log" 2>&1 < /dev/null &
  for _ in $(seq 1 12); do
    curl -sf http://127.0.0.1:18789/ >/dev/null 2>&1 && break
    sleep 1
  done
fi

echo "=== [5/5] Restarting Trusted Host Command Deck (:8095) in ${MODE^^} mode ==="
pkill -f "mailroom/wishlist_ui.py" >/dev/null 2>&1 || true
sleep 1
MAILROOM_FEEDS_MODE="${FEEDS_MODE}" setsid python3 "${REPO_DIR}/mailroom/wishlist_ui.py" \
  --host 127.0.0.1 --port 8095 \
  --priorities "${REPO_DIR}/config/priorities.yaml" \
  --sources "${REPO_DIR}/config/sources.yaml" \
  --state-file "${REPO_DIR}/reports/tracked.json" \
  >/tmp/pierre_command_deck.log 2>&1 < /dev/null &
sleep 1
curl -fsS http://127.0.0.1:8095/health && echo ""
echo "Switched Pierre Mailroom cleanly to ${MODE^^} mode!"
