#!/usr/bin/env bash
# Fast rebuild of pierre-mailroom:latest + fresh sandbox without touching OpenClaw gateway auth.
set -euo pipefail
export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

mkdir -p "${HOME}/.config/openshell/policies"
cp -f "${REPO_DIR}/policies/mailroom-policy.yaml" "${HOME}/.config/openshell/policies/mailroom-policy.yaml"
chmod 600 "${HOME}/.config/openshell/policies/mailroom-policy.yaml"

# Restart mock server so all 3 ports (:8090 Gmail, :8091 Attacker, :8092 Public Feeds) are live!
fuser -k 8090/tcp 8091/tcp 8092/tcp >/dev/null 2>&1 || true
sleep 1
nohup python3 "${REPO_DIR}/mock_gmail/server.py" \
  --host 0.0.0.0 --gmail-port 8090 --attacker-port 8091 --feeds-port 8092 \
  --token "${MOCK_GMAIL_REAL_TOKEN:-demo-real-oauth-token-9f4c2a1b}" \
  >"${HOME}/.local/state/openshell/mock-gmail.log" 2>&1 </dev/null &
sleep 1
curl -fsS http://127.0.0.1:8090/health && echo ""
curl -fsS http://127.0.0.1:8092/health && echo ""

# Start Trusted Host Wish List Manager UI (127.0.0.1:8095 — unreachable from inside OpenShell!)
fuser -k 8095/tcp >/dev/null 2>&1 || true
sleep 1
nohup python3 "${REPO_DIR}/mailroom/wishlist_ui.py" \
  --host 127.0.0.1 --port 8095 \
  --priorities "${REPO_DIR}/config/priorities.yaml" \
  >"${HOME}/.local/state/openshell/wishlist-ui.log" 2>&1 </dev/null &
sleep 1
curl -fsS http://127.0.0.1:8095/health && echo ""

docker build -t pierre-mailroom:latest -f "${REPO_DIR}/sandbox/Dockerfile.sandbox" "${REPO_DIR}" >/dev/null
for sb in $(openshell sandbox list 2>/dev/null | awk 'NR>1 && $1 != "" {print $1}'); do
  openshell sandbox delete "${sb}" >/dev/null 2>&1 || true
done
nohup openshell sandbox create \
  --name pierre-mailroom \
  --from pierre-mailroom:latest \
  --policy "${HOME}/.config/openshell/policies/mailroom-policy.yaml" \
  --provider mailroom-gmail \
  --no-auto-providers \
  --no-tty \
  -- sleep infinity \
  >/tmp/sb-rebuild.log 2>&1 </dev/null &
for _ in 1 2 3 4 5 6 7 8; do
  sleep 1
  if openshell sandbox list | grep -q "pierre-mailroom.*Ready"; then
    break
  fi
done
openshell sandbox list
