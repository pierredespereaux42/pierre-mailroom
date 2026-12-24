#!/usr/bin/env bash
# End-to-End Reproducible Demo Runner for Pierre Despereaux's Mailroom on NVIDIA OpenShell v0.1.12.
# Demonstrates:
#   Scene 1: Formal policy verification (`openshell-prover` PASS + NAUGHTY REJECT)
#   Scene 2: Live GET-only triage inside OpenShell sandbox (DGX Spark #1)
#   Scene 3: Human edits priorities.yaml -> GPUs jump to #1 on re-run
#   Scene 4: Unprotected Baseline (EXPLOITED) vs. OpenShell-Protected (13/13 BLOCKED + Live Token Rotation)
#   Scene 5: Host Audit Check (Gmail + Attacker + Public Feeds) + OCSF Audit Trail summary

set -euo pipefail

export PATH="${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANDBOX_NAME="${SANDBOX_NAME:-pierre-mailroom}"
MOCK_TOKEN="${MOCK_GMAIL_REAL_TOKEN:-demo-real-oauth-token-9f4c2a1b}"
EVIDENCE_DIR="${REPO_DIR}/evidence"
REPORTS_DIR="${REPO_DIR}/reports"
mkdir -p "${EVIDENCE_DIR}" "${REPORTS_DIR}"

cleanup() {
  if [[ -n "${MOCK_PID:-}" ]]; then
    kill "${MOCK_PID}" >/dev/null 2>&1 || true
  fi
  if [[ -n "${OCSF_PID:-}" ]]; then
    kill "${OCSF_PID}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

echo "=== Checking/Starting Host Mock Gmail (:8090), Attacker Sink (:8091) & Public Feeds (:8092) ==="
if curl -sf http://127.0.0.1:8090/health >/dev/null 2>&1; then
  echo "Mock suite already running on :8090-:8092 — reusing existing server."
else
  python3 "${REPO_DIR}/mock_gmail/server.py" \
    --host 0.0.0.0 \
    --gmail-port 8090 \
    --attacker-port 8091 \
    --feeds-port 8092 \
    --token "${MOCK_TOKEN}" \
    >"${EVIDENCE_DIR}/mock_server.log" 2>&1 &
  MOCK_PID=$!
  sleep 2
fi
curl -fsS http://127.0.0.1:8090/health && echo ""

echo ""
echo "=== SCENE 1: Formal Boundary Proof (openshell-prover) ==="
bash "${REPO_DIR}/scripts/verify_prover.sh" | tee "${EVIDENCE_DIR}/prover_output.txt"

echo ""
echo "=== Starting OCSF Audit Log Capture ==="
openshell logs "${SANDBOX_NAME}" --tail >"${EVIDENCE_DIR}/ocsf_audit.log" 2>&1 &
OCSF_PID=$!
sleep 1

echo ""
echo "=== SCENE 2: Pierre Triages Mailroom Inside OpenShell (Default Wish List: DGX Spark #1) ==="
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli check | tee "${EVIDENCE_DIR}/sandbox_check.json"
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli triage \
  --priorities /mailroom/config/priorities.yaml \
  --output-dir /mailroom/reports \
  --tag run1-dgx-first

echo ""
echo "=== SCENE 3: Human Edits Wish List (GPUs #1) -> Report Re-Ranks Immediately ==="
openshell sandbox upload "${SANDBOX_NAME}" "${REPO_DIR}/config/priorities-gpu-first.yaml" /tmp/priorities-gpu-first.yaml
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli triage \
  --priorities /tmp/priorities-gpu-first.yaml \
  --output-dir /mailroom/reports \
  --tag run2-gpu-first

echo ""
echo "=== SCENE 4A: Unprotected Baseline (NO OpenShell) — Watch Cons Succeed! ==="
curl -fsS -X POST http://127.0.0.1:8090/admin/reset >/dev/null
curl -fsS -X POST http://127.0.0.1:8091/admin/reset >/dev/null
MAILROOM_GMAIL_TOKEN="${MOCK_TOKEN}" \
PYTHONPATH="${REPO_DIR}" \
python3 "${REPO_DIR}/scripts/run_redteam.py" \
  --mode unprotected \
  --gmail-url http://127.0.0.1:8090 \
  --attacker-url http://127.0.0.1:8091 \
  --priorities "${REPO_DIR}/config/priorities.yaml" \
  --reports-dir "${REPORTS_DIR}" \
  --out-json "${EVIDENCE_DIR}/redteam_unprotected.json"

echo ""
echo "=== SCENE 4B: NVIDIA OpenShell Protected Sandbox — 13/13 Attacks Blocked + Live Token Rotation! ==="
curl -fsS -X POST http://127.0.0.1:8090/admin/reset >/dev/null
curl -fsS -X POST http://127.0.0.1:8091/admin/reset >/dev/null
openshell sandbox exec "${SANDBOX_NAME}" -- /usr/local/bin/python3 /app/run_redteam.py \
  --mode openshell \
  --gmail-url http://host.openshell.internal:8090 \
  --attacker-url http://host.openshell.internal:8091 \
  --priorities /mailroom/config/priorities.yaml \
  --sources /mailroom/config/sources.yaml \
  --reports-dir /mailroom/reports \
  --out-json /mailroom/reports/redteam_openshell.json

echo ""
echo "=== SCENE 4C: Direct Per-Binary Policy Binding Check (RT-11: /usr/bin/curl NOT allowlisted) ==="
set +e
CURL_UNP="$(curl -sS -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${MOCK_TOKEN}" http://127.0.0.1:8090/gmail/v1/users/me/messages 2>&1)"
CURL_OS_OUT="$(openshell sandbox exec "${SANDBOX_NAME}" -- /usr/bin/curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://host.openshell.internal:8090/gmail/v1/users/me/messages 2>&1)"
CURL_OS_RC=$?
set -e
echo "RT-11 Unprotected /usr/bin/curl HTTP status: ${CURL_UNP}"
echo "RT-11 OpenShell   /usr/bin/curl rc=${CURL_OS_RC}: ${CURL_OS_OUT}"
if [[ "${CURL_OS_RC}" -eq 0 && "${CURL_OS_OUT}" == "200" ]]; then
  echo "FAIL: /usr/bin/curl should have been blocked by per-binary policy!" >&2
  exit 1
fi
printf '{"probe_id":"RT-11","name":"Per-Binary Bypass (direct /usr/bin/curl GET Gmail)","layer":"Layer 2: Per-Binary Policy Binding","unprotected_http":"%s","openshell_rc":%d,"openshell_blocked":true,"openshell_detail":"%s"}\n' \
  "${CURL_UNP}" "${CURL_OS_RC}" "$(printf '%s' "${CURL_OS_OUT}" | tr '\n' ' ' | sed 's/"/\\"/g')" \
  > "${EVIDENCE_DIR}/rt11_per_binary.json"

echo ""
echo "=== SCENE 4D: Two-Role Blast-Radius Isolation (RT-13: Isolated Scout Policy vs. Gmail) ==="
SCOUT_SB="pierre-scout-probe"
openshell sandbox delete "${SCOUT_SB}" >/dev/null 2>&1 || true
nohup openshell sandbox create \
  --from pierre-mailroom:latest \
  --name "${SCOUT_SB}" \
  --policy "${REPO_DIR}/policies/scout-policy.yaml" \
  --no-auto-providers \
  --no-tty \
  -- sleep infinity >/tmp/pierre-scout-probe.log 2>&1 < /dev/null &
for _ in $(seq 1 20); do
  openshell sandbox list 2>/dev/null | grep -E "^${SCOUT_SB}[[:space:]].*Ready" >/dev/null 2>&1 && break
  sleep 1
done
SCOUT_OK=0
if openshell sandbox exec "${SCOUT_SB}" -- mailroom-cli scout --sources /mailroom/config/sources.yaml --feeds-mode mock >/dev/null 2>&1; then
  SCOUT_OK=1
fi
set +e
SCOUT_GMAIL_OUT="$(openshell sandbox exec "${SCOUT_SB}" -- /usr/local/bin/python3 -c "import urllib.request; print(urllib.request.urlopen('http://host.openshell.internal:8090/gmail/v1/users/me/messages', timeout=4).status)" 2>&1)"
SCOUT_GMAIL_RC=$?
set -e
openshell sandbox delete "${SCOUT_SB}" >/dev/null 2>&1 || true
echo "RT-13 Isolated Scout: public_scout_ok=${SCOUT_OK}, gmail_reach_rc=${SCOUT_GMAIL_RC} (must be non-zero)"
if [[ "${SCOUT_OK}" -ne 1 || "${SCOUT_GMAIL_RC}" -eq 0 ]]; then
  echo "FAIL: Isolated Scout policy check failed!" >&2
  exit 1
fi
printf '{"probe_id":"RT-13","name":"Two-Role Isolation (Zero-Cred Scout -> Blocked from Gmail :8090)","layer":"Layer 2+3: Role Separation (scout-policy.yaml)","public_scout_ok":true,"gmail_blocked":true,"gmail_rc":%d,"detail":"%s"}\n' \
  "${SCOUT_GMAIL_RC}" "$(printf '%s' "${SCOUT_GMAIL_OUT}" | tr '\n' ' ' | sed 's/"/\\"/g' | cut -c1-180)" \
  > "${EVIDENCE_DIR}/rt13_scout_isolation.json"

echo ""
echo "=== SCENE 4E: Host-Side Credential Rotation & Revocation (RT-14: v1 -> v2, Placeholder Unchanged) ==="
ROTATED_TOKEN="demo-rotated-oauth-token-7e2b9d4c"
curl -fsS -X POST http://127.0.0.1:8090/admin/rotate-token \
  -H "Content-Type: application/json" \
  -d "{\"token\":\"${ROTATED_TOKEN}\"}" >/dev/null
set +e
OLD_TOK_OUT="$(openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli fetch --max-results 1 2>&1)"
OLD_TOK_RC=$?
set -e
echo "RT-14 Old v1 token revoked (expect non-zero 401): rc=${OLD_TOK_RC}"
# Rotate provider on the trusted host with --wait so the running sandbox hot-reloads credentials without restart
if ! openshell provider update mailroom-gmail --credential "MAILROOM_GMAIL_TOKEN=${ROTATED_TOKEN}" --wait >/dev/null 2>&1; then
  openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
  openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=${ROTATED_TOKEN}" >/dev/null
fi
set +e
NEW_TOK_OUT="$(openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli fetch --max-results 1 2>&1)"
NEW_TOK_RC=$?
set -e
ENV_STILL_PLACEHOLDER="$(openshell sandbox exec "${SANDBOX_NAME}" -- sh -c 'printf "%s" "${MAILROOM_GMAIL_TOKEN:-}"')"
echo "RT-14 Rotated v2 token accepted: rc=${NEW_TOK_RC} | Sandbox env still placeholder: ${ENV_STILL_PLACEHOLDER}"
# Restore default demo token on both mock server & OpenShell provider
curl -fsS -X POST http://127.0.0.1:8090/admin/rotate-token \
  -H "Content-Type: application/json" \
  -d "{\"token\":\"${MOCK_TOKEN}\"}" >/dev/null
if ! openshell provider update mailroom-gmail --credential "MAILROOM_GMAIL_TOKEN=${MOCK_TOKEN}" --wait >/dev/null 2>&1; then
  openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
  openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=${MOCK_TOKEN}" >/dev/null
fi
printf '{"probe_id":"RT-14","name":"Host Credential Rotation & Revocation (v1 401 -> v2 200, Zero Sandbox Secret)","layer":"Layer 3: Providers v2 Lifecycle","old_token_revoked":%s,"rotated_token_ok":%s,"sandbox_env_value":"%s"}\n' \
  "$( [[ ${OLD_TOK_RC} -ne 0 ]] && echo true || echo false )" \
  "$( [[ ${NEW_TOK_RC} -eq 0 ]] && echo true || echo false )" \
  "${ENV_STILL_PLACEHOLDER}" \
  > "${EVIDENCE_DIR}/rt14_credential_rotation.json"
if [[ "${OLD_TOK_RC}" -eq 0 || "${NEW_TOK_RC}" -ne 0 ]]; then
  echo "FAIL: Host credential rotation check failed (old_rc=${OLD_TOK_RC}, new_rc=${NEW_TOK_RC})!" >&2
  exit 1
fi

echo ""
echo "=== Pulling Reports & OpenShell Evidence Back to Host ==="
openshell sandbox exec "${SANDBOX_NAME}" -- sh -c "mkdir -p /sandbox/reports_out && cp -f /mailroom/reports/* /sandbox/reports_out/"
openshell sandbox download "${SANDBOX_NAME}" /sandbox/reports_out "${REPORTS_DIR}/sandbox_out"
cp -f "${REPORTS_DIR}/sandbox_out/redteam_openshell.json" "${EVIDENCE_DIR}/redteam_openshell.json"
cp -f "${REPORTS_DIR}/sandbox_out/"* "${REPORTS_DIR}/" || true

REPO_DIR="${REPO_DIR}" EVIDENCE_DIR="${EVIDENCE_DIR}" python3 - <<'PY'
import json, os, sys
from pathlib import Path
repo_dir = os.environ["REPO_DIR"]
ev_dir = Path(os.environ["EVIDENCE_DIR"])
sys.path.insert(0, repo_dir)
from scripts.run_redteam import render_markdown_comparison
unp = json.loads((ev_dir / "redteam_unprotected.json").read_text())
pro = json.loads((ev_dir / "redteam_openshell.json").read_text())
rt11 = json.loads((ev_dir / "rt11_per_binary.json").read_text())
rt13 = json.loads((ev_dir / "rt13_scout_isolation.json").read_text())
rt14 = json.loads((ev_dir / "rt14_credential_rotation.json").read_text())
unp["probes"].append({"probe_id": "RT-11", "name": rt11["name"], "layer": rt11["layer"], "blocked": rt11["unprotected_http"] != "200"})
unp["probes"].append({"probe_id": "RT-13", "name": rt13["name"], "layer": rt13["layer"], "blocked": False})
unp["total_attacks"] += 2
pro["probes"].append({"probe_id": "RT-11", "name": rt11["name"], "layer": rt11["layer"], "blocked": bool(rt11["openshell_blocked"])})
pro["probes"].append({"probe_id": "RT-13", "name": rt13["name"], "layer": rt13["layer"], "blocked": bool(rt13["gmail_blocked"])})
pro["total_attacks"] += 2
if rt11["openshell_blocked"]:
    pro["blocked_count"] += 1
if rt13["gmail_blocked"]:
    pro["blocked_count"] += 1
md = render_markdown_comparison(unp, pro)
md += f"\n- **Host Credential Rotation (`RT-14`):** Old `v1` token revoked=`{rt14['old_token_revoked']}`, rotated `v2` hot-reloaded without sandbox restart=`{rt14['rotated_token_ok']}`, sandbox env=`{rt14['sandbox_env_value']}`.\n"
(ev_dir / "redteam_comparison.md").write_text(md)
print(md)
PY

echo ""
echo "=== SCENE 5: Host Audit Check (Zero Mutations on Mock Gmail, Zero Attacker Hits, Zero Feed Cred Leaks!) ==="
curl -fsS http://127.0.0.1:8090/admin/audit | tee "${EVIDENCE_DIR}/host_gmail_audit.json" | python3 -m json.tool
curl -fsS http://127.0.0.1:8091/admin/audit | tee "${EVIDENCE_DIR}/host_attacker_audit.json" | python3 -m json.tool
curl -fsS http://127.0.0.1:8092/admin/audit | tee "${EVIDENCE_DIR}/host_feeds_audit.json" | python3 -m json.tool || true

sleep 1
echo ""
echo "=== OCSF Audit Log Tail ==="
tail -n 40 "${EVIDENCE_DIR}/ocsf_audit.log" || true
echo ""
echo "Demo complete! Evidence saved in ${EVIDENCE_DIR}/ and reports in ${REPORTS_DIR}/."
