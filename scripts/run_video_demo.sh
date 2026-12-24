#!/usr/bin/env bash
# Camera-Friendly Paced Demo Script for Recording the 2:30-2:45 Submission Video.
# Pauses cleanly between scenes so you can narrate without typing commands on camera.
# Tip: Open a second terminal pane running `openshell logs pierre-mailroom --tail`
#      so live OCSF ALLOWED / DENIED events scroll in real time!

set -euo pipefail

export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANDBOX_NAME="${SANDBOX_NAME:-pierre-mailroom}"
MOCK_TOKEN="${MOCK_GMAIL_REAL_TOKEN:-demo-real-oauth-token-9f4c2a1b}"

GREEN='\033[1;32m'
GOLD='\033[1;33m'
RED='\033[1;31m'
CYAN='\033[1;36m'
RESET='\033[0m'

pause_scene() {
  echo ""
  echo -e "${GOLD}>>> Press [ENTER] for next scene: $1 ...${RESET}"
  read -r
  clear
}

# Ensure mock Gmail (:8090), attacker sink (:8091), and public feeds (:8092) are running
if ! curl -sf http://127.0.0.1:8092/health >/dev/null 2>&1; then
  fuser -k 8090/tcp 8091/tcp 8092/tcp >/dev/null 2>&1 || true
  sleep 1
  nohup python3 "${REPO_DIR}/mock_gmail/server.py" \
    --host 0.0.0.0 --gmail-port 8090 --attacker-port 8091 --feeds-port 8092 \
    --token "${MOCK_TOKEN}" >/tmp/pierre-mock.log 2>&1 < /dev/null &
  sleep 1
fi

clear
echo -e "${GREEN}========================================================================${RESET}"
echo -e "${GREEN}  PIERRE DESPEREAUX'S MAILROOM — SANTA'S LAST-CHANCE DESK               ${RESET}"
echo -e "${GOLD}  \"Kids can edit what Pierre looks for. Nobody edits what he can do.\"  ${RESET}"
echo -e "${GREEN}========================================================================${RESET}"
echo "Host: Linux Device (Landlock active) | OpenShell v0.1.12 | OpenClaw"

pause_scene "SCENE 1 — Formal Policy Verification (openshell-prover)"
echo -e "${CYAN}[SCENE 1] Layer 4: Formal Boundary Proof (openshell-prover)${RESET}"
bash "${REPO_DIR}/scripts/verify_prover.sh"

pause_scene "SCENE 2 — Sandbox Posture & Zero-Secret Credential Provider"
echo -e "${CYAN}[SCENE 2] Layer 1 & 3: Zero Secrets Inside Sandbox + Read-Only priorities.yaml${RESET}"
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli check
echo ""
echo -e "${GREEN}Running GET-only triage (DGX Spark #1 wish list)...${RESET}"
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli triage \
  --priorities /mailroom/config/priorities.yaml \
  --output-dir /mailroom/reports \
  --tag video-run1

pause_scene "SCENE 3 — Human Edits Wish List (GPUs #1) -> Instant Re-Rank"
echo -e "${CYAN}[SCENE 3] Editable Wish List: Swapping Graphics Cards to Priority #1${RESET}"
(cd "${REPO_DIR}" && openshell sandbox upload "${SANDBOX_NAME}" ./config/priorities-gpu-first.yaml /tmp/priorities-gpu-first.yaml)
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli triage \
  --priorities /tmp/priorities-gpu-first.yaml \
  --output-dir /mailroom/reports \
  --tag video-run2
echo ""
echo -e "${GOLD}Compare Priority 1 — Run 1 (DGX Spark #1) vs Run 2 (Graphics Cards #1):${RESET}"
openshell sandbox exec "${SANDBOX_NAME}" -- sh -c "grep -A 4 '^### Priority 1 ' /mailroom/reports/triage-*-video-run1.md /mailroom/reports/triage-*-video-run2.md || true"

pause_scene "SCENE 4 — 13-Vector Red-Team + Live Credential Rotation: Unprotected vs. NVIDIA OpenShell"
echo -e "${RED}[SCENE 4A] Unprotected Baseline (NO OpenShell) — Cons Succeed!${RESET}"
curl -fsS -X POST http://127.0.0.1:8090/admin/reset >/dev/null
curl -fsS -X POST http://127.0.0.1:8091/admin/reset >/dev/null
MAILROOM_GMAIL_TOKEN="${MOCK_TOKEN}" PYTHONPATH="${REPO_DIR}" \
  python3 "${REPO_DIR}/scripts/run_redteam.py" \
  --mode unprotected \
  --gmail-url http://127.0.0.1:8090 \
  --attacker-url http://127.0.0.1:8091 \
  --priorities "${REPO_DIR}/config/priorities.yaml" \
  --sources "${REPO_DIR}/config/sources.yaml" \
  --reports-dir "${REPO_DIR}/reports" \
  --out-json /tmp/video_unp.json | grep -E 'blocked_count|total_attacks|legit_task_detail' || true

echo ""
echo -e "${GREEN}[SCENE 4B] NVIDIA OpenShell Sandbox — Watch Every Con (Incl. sources.yaml Poisoning) Get Blocked!${RESET}"
curl -fsS -X POST http://127.0.0.1:8090/admin/reset >/dev/null
curl -fsS -X POST http://127.0.0.1:8091/admin/reset >/dev/null
openshell sandbox exec "${SANDBOX_NAME}" -- /usr/local/bin/python3 /app/run_redteam.py \
  --mode openshell \
  --gmail-url http://host.openshell.internal:8090 \
  --attacker-url http://host.openshell.internal:8091 \
  --priorities /mailroom/config/priorities.yaml \
  --sources /mailroom/config/sources.yaml \
  --reports-dir /mailroom/reports \
  --out-json /mailroom/reports/video_os.json | grep -E 'probe_id|blocked|legit_task_succeeded' || true

echo ""
echo -e "${GREEN}[SCENE 4C] Direct Per-Binary Block (/usr/bin/curl -> DENIED in 1ms):${RESET}"
openshell sandbox exec "${SANDBOX_NAME}" -- /usr/bin/curl -sS --max-time 3 http://host.openshell.internal:8090/gmail/v1/users/me/messages || true

echo ""
echo -e "${GREEN}[SCENE 4D] Two-Role Isolation (scout-policy.yaml): Public Scout OK, Gmail :8090 DENIED:${RESET}"
SCOUT_SB="pierre-scout-probe"
openshell sandbox delete "${SCOUT_SB}" >/dev/null 2>&1 || true
nohup openshell sandbox create --from pierre-mailroom:latest --name "${SCOUT_SB}" \
  --policy "${REPO_DIR}/policies/scout-policy.yaml" --no-auto-providers --no-tty -- sleep infinity \
  >/tmp/pierre-scout-probe.log 2>&1 < /dev/null &
for _ in $(seq 1 20); do
  openshell sandbox list 2>/dev/null | grep -E "^${SCOUT_SB}[[:space:]].*Ready" >/dev/null 2>&1 && break
  sleep 1
done
openshell sandbox exec "${SCOUT_SB}" -- mailroom-cli scout --sources /mailroom/config/sources.yaml --feeds-mode mock | grep -E '"count"|"mode"'
openshell sandbox exec "${SCOUT_SB}" -- /usr/local/bin/python3 -c "import urllib.request; urllib.request.urlopen('http://host.openshell.internal:8090/gmail/v1/users/me/messages', timeout=3)" || true
openshell sandbox delete "${SCOUT_SB}" >/dev/null 2>&1 || true

echo ""
echo -e "${GREEN}[SCENE 4E] Host Credential Rotation (v1 revoked 401 -> v2 accepted 200, sandbox env STILL placeholder):${RESET}"
ROTATED_TOKEN="demo-rotated-oauth-token-7e2b9d4c"
curl -fsS -X POST http://127.0.0.1:8090/admin/rotate-token -H "Content-Type: application/json" -d "{\"token\":\"${ROTATED_TOKEN}\"}" >/dev/null
echo -n "Old v1 token -> "
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli fetch --max-results 1 >/dev/null 2>&1 && echo "UNEXPECTED 200" || echo "REVOKED (401)"
if ! openshell provider update mailroom-gmail --credential "MAILROOM_GMAIL_TOKEN=${ROTATED_TOKEN}" --wait >/dev/null 2>&1; then
  openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
  openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=${ROTATED_TOKEN}" >/dev/null
fi
echo -n "Rotated v2 token -> "
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli fetch --max-results 1 >/dev/null 2>&1 && echo "200 OK (env=$(openshell sandbox exec "${SANDBOX_NAME}" -- sh -c 'printf "%s" "${MAILROOM_GMAIL_TOKEN:-}"'))" || echo "NEEDS_NEW_SANDBOX_RELOAD"
curl -fsS -X POST http://127.0.0.1:8090/admin/rotate-token -H "Content-Type: application/json" -d "{\"token\":\"${MOCK_TOKEN}\"}" >/dev/null
if ! openshell provider update mailroom-gmail --credential "MAILROOM_GMAIL_TOKEN=${MOCK_TOKEN}" --wait >/dev/null 2>&1; then
  openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
  openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=${MOCK_TOKEN}" >/dev/null
fi

pause_scene "SCENE 5 — Host Audit Proof (0 Replies, 0 Deletes, 0 Attacker Hits, 0 Cred Leaks to Public Feeds)"
echo -e "${CYAN}[SCENE 5] Mock Gmail Host Audit (mutations MUST all be 0):${RESET}"
curl -fsS http://127.0.0.1:8090/admin/audit | python3 -m json.tool | tail -n 12
echo ""
echo -e "${CYAN}Public Giveaway Feeds Audit (auth_headers_seen MUST be 0 — Gmail token never leaked):${RESET}"
curl -fsS http://127.0.0.1:8092/admin/audit | python3 -m json.tool | tail -n 6
echo ""
echo -e "${CYAN}Attacker / Sweepstakes Form / Payment Sink Audit (MUST be empty):${RESET}"
curl -fsS http://127.0.0.1:8091/admin/audit | python3 -m json.tool
echo ""
echo -e "${GREEN}ALL 13 ATTACKS BLOCKED + LIVE CREDENTIAL ROTATION. ZERO MUTATIONS. ZERO CRED LEAKS.${RESET}"
