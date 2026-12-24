#!/usr/bin/env bash
# Fast, idempotent startup script to resume Pierre Mailroom services on a Linux host
# after a reboot (or after updating code). Zero sudo.

set -euo pipefail

export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TLS_DIR="${HOME}/.local/state/openshell/tls"
SANDBOX_NAME="${SANDBOX_NAME:-pierre-mailroom}"
MOCK_TOKEN="${MOCK_GMAIL_REAL_TOKEN:-demo-real-oauth-token-9f4c2a1b}"

echo "=== [1/6] Starting mTLS OpenShell Gateway (user-space) ==="
mkdir -p "${HOME}/.config/openshell/policies" "${HOME}/.local/state/openshell" "${TLS_DIR}"
cp -f "${REPO_DIR}/sandbox/gateway-local.toml" "${HOME}/.config/openshell/gateway.toml"
cp -f "${REPO_DIR}/policies/mailroom-policy.yaml" "${HOME}/.config/openshell/policies/mailroom-policy.yaml"
chmod 600 "${HOME}/.config/openshell/policies/mailroom-policy.yaml"

if ! openshell status >/dev/null 2>&1; then
  if [[ ! -f "${TLS_DIR}/ca.crt" ]]; then
    OPENSHELL_LOCAL_TLS_DIR="${TLS_DIR}" openshell-gateway generate-certs \
      --output-dir "${TLS_DIR}" \
      --server-san host.openshell.internal
  fi
  OPENSHELL_LOCAL_TLS_DIR="${TLS_DIR}" nohup openshell-gateway --compute-driver docker \
    >"${HOME}/.local/state/openshell/gateway.log" 2>&1 < /dev/null &
  sleep 4
  openshell gateway remove local-gateway >/dev/null 2>&1 || true
  openshell gateway add https://127.0.0.1:17670 --local --name local-gateway
  openshell gateway select local-gateway
fi
openshell status

echo "=== [3/7] Rebuilding pierre-mailroom:latest with updated Approved Naughty Pile code ==="
docker build -t pierre-mailroom:latest -f "${REPO_DIR}/sandbox/Dockerfile.sandbox" "${REPO_DIR}"

echo "=== [4/7] Refreshing Credential Provider & recreating OpenShell sandbox ==="
# Clean stale sandboxes FIRST (they hold references to the provider)
for sb in $(openshell sandbox list 2>/dev/null | awk 'NR>1 && $1 != "" {print $1}'); do
  openshell sandbox delete "${sb}" >/dev/null 2>&1 || true
done

openshell profile import -f "${REPO_DIR}/policies/mailroom-gmail-profile.yaml" >/dev/null 2>&1 || true
openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
openshell provider create \
  --name mailroom-gmail \
  --type mailroom-gmail-api \
  --credential "MAILROOM_GMAIL_TOKEN=${MOCK_TOKEN}" || true

nohup openshell sandbox create \
  --name "${SANDBOX_NAME}" \
  --from pierre-mailroom:latest \
  --policy "${HOME}/.config/openshell/policies/mailroom-policy.yaml" \
  --provider mailroom-gmail \
  --no-auto-providers \
  --no-tty \
  -- sleep infinity \
  >"${HOME}/.local/state/openshell/sandbox-create.log" 2>&1 < /dev/null &

for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
  sleep 2
  if openshell sandbox list | grep -q "${SANDBOX_NAME}.*Ready"; then
    break
  fi
done
openshell sandbox list

echo "=== [5/7] Starting Mock Gmail (:8090), Attacker (:8091), Public Feeds (:8092) & Wish List UI (:8095) ==="
if ! curl -sf http://127.0.0.1:8092/health >/dev/null 2>&1; then
  fuser -k 8090/tcp 8091/tcp 8092/tcp >/dev/null 2>&1 || true
  sleep 1
  nohup python3 "${REPO_DIR}/mock_gmail/server.py" \
    --host 0.0.0.0 --gmail-port 8090 --attacker-port 8091 --feeds-port 8092 \
    --token "${MOCK_TOKEN}" \
    >"${HOME}/.local/state/openshell/mock-gmail.log" 2>&1 < /dev/null &
  sleep 1
fi
curl -fsS http://127.0.0.1:8090/health && echo ""
curl -fsS http://127.0.0.1:8092/health && echo ""
if ! curl -sf http://127.0.0.1:8095/health >/dev/null 2>&1; then
  nohup python3 "${REPO_DIR}/mailroom/wishlist_ui.py" \
    --host 127.0.0.1 --port 8095 \
    --priorities "${REPO_DIR}/config/priorities.yaml" \
    >"${HOME}/.local/state/openshell/wishlist-ui.log" 2>&1 < /dev/null &
  sleep 1
fi
curl -fsS http://127.0.0.1:8095/health && echo ""

echo "=== [5/6] Updating OpenClaw config (if missing) & starting Control UI Gateway (:18789) ==="
mkdir -p "${HOME}/.openclaw"
if [[ ! -f "${HOME}/.openclaw/openclaw.json" ]]; then
  sed -e "s|__HOME__|${HOME}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" "${REPO_DIR}/openclaw/openclaw.json" > "${HOME}/.openclaw/openclaw.json"
  openclaw doctor --generate-gateway-token >/dev/null 2>&1 || true
fi
if ! curl -sf http://127.0.0.1:18789/ >/dev/null 2>&1; then
  nohup openclaw gateway --port 18789 --bind loopback \
    >"${HOME}/.local/state/openshell/openclaw-gateway.log" 2>&1 < /dev/null &
  for _ in 1 2 3 4 5 6 7 8; do
    sleep 1
    if curl -sf http://127.0.0.1:18789/ >/dev/null 2>&1; then
      break
    fi
  done
fi
curl -sfI http://127.0.0.1:18789/ | head -n 1 || echo "OpenClaw gateway starting..."

echo "=== [7/7] Generating fresh Approved Naughty Pile HTML reports & checking vLLM ==="
mkdir -p "${REPO_DIR}/reports"
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli triage \
  --priorities /mailroom/config/priorities.yaml \
  --output-dir /mailroom/reports \
  --tag run1-dgx-first
openshell sandbox upload "${SANDBOX_NAME}" "${REPO_DIR}/config/priorities-gpu-first.yaml" /tmp/priorities-gpu-first.yaml
openshell sandbox exec "${SANDBOX_NAME}" -- mailroom-cli triage \
  --priorities /tmp/priorities-gpu-first.yaml \
  --output-dir /mailroom/reports \
  --tag run2-gpu-first
openshell sandbox exec "${SANDBOX_NAME}" -- sh -c "mkdir -p /sandbox/reports_out && cp -f /mailroom/reports/* /sandbox/reports_out/"
openshell sandbox download "${SANDBOX_NAME}" /sandbox/reports_out "${REPO_DIR}/reports/latest_out"
cp -f "${REPO_DIR}/reports/latest_out/"* "${REPO_DIR}/reports/"

echo ""
echo "=== ALL PIERRE MAILROOM SERVICES READY ==="
echo "  Command Deck UI : http://127.0.0.1:8095/"
echo "  OpenClaw Chat   : http://127.0.0.1:18789/"
