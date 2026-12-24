#!/usr/bin/env bash
# Zero-sudo Setup Script for any Linux x86_64/ARM64 device (Docker + Landlock).

set -euo pipefail

export PATH="${HOME}/.local/bin:${PATH}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPENSHELL_VERSION="${OPENSHELL_VERSION:-v0.1.12}"
MOCK_TOKEN="${MOCK_GMAIL_REAL_TOKEN:-demo-real-oauth-token-9f4c2a1b}"
SANDBOX_NAME="${SANDBOX_NAME:-pierre-mailroom}"
TLS_DIR="${HOME}/.local/state/openshell/tls"

echo "=== [1/7] Checking kernel Landlock LSM support ==="
if [[ -r /sys/kernel/security/lsm ]]; then
  LSM_LIST="$(cat /sys/kernel/security/lsm)"
  echo "Active kernel LSMs: ${LSM_LIST}"
  if [[ "${LSM_LIST}" != *"landlock"* ]]; then
    echo "WARNING: 'landlock' not active in /sys/kernel/security/lsm!"
    echo "         Enable lsm=...,landlock or switch landlock.compatibility to best_effort."
  fi
fi

echo "=== [2/7] Installing user-space NVIDIA OpenShell ${OPENSHELL_VERSION} (zero sudo) ==="
if ! command -v openshell >/dev/null 2>&1 || ! command -v openshell-prover >/dev/null 2>&1; then
  OPENSHELL_VERSION="${OPENSHELL_VERSION}" bash "${REPO_DIR}/scripts/install_openshell_userspace.sh"
fi
openshell --version
openshell-prover --version

echo "=== [3/7] Starting mTLS + Sandbox-JWT OpenShell Gateway (user-space) ==="
mkdir -p "${HOME}/.config/openshell/policies" "${HOME}/.local/state/openshell" "${TLS_DIR}"
cp -f "${REPO_DIR}/sandbox/gateway-local.toml" "${HOME}/.config/openshell/gateway.toml"
cp -f "${REPO_DIR}/policies/mailroom-policy.yaml" "${HOME}/.config/openshell/policies/mailroom-policy.yaml"
chmod 600 "${HOME}/.config/openshell/policies/mailroom-policy.yaml"
if ! openshell status >/dev/null 2>&1; then
  OPENSHELL_LOCAL_TLS_DIR="${TLS_DIR}" openshell-gateway generate-certs \
    --output-dir "${TLS_DIR}" \
    --server-san host.openshell.internal
  OPENSHELL_LOCAL_TLS_DIR="${TLS_DIR}" nohup openshell-gateway --compute-driver docker \
    >"${HOME}/.local/state/openshell/gateway.log" 2>&1 < /dev/null &
  sleep 4
  openshell gateway remove local-gateway >/dev/null 2>&1 || true
  openshell gateway add https://127.0.0.1:17670 --local --name local-gateway
  openshell gateway select local-gateway
fi
openshell status

echo "=== [4/7] Building Pierre Mailroom sandbox image (pierre-mailroom:latest) ==="
docker build -t pierre-mailroom:latest -f "${REPO_DIR}/sandbox/Dockerfile.sandbox" "${REPO_DIR}"

echo "=== [5/7] Running formal boundary verification (openshell-prover) ==="
bash "${REPO_DIR}/scripts/verify_prover.sh"

echo "=== [6/7] Importing Providers v2 Profile & Creating Credential Provider ==="
openshell profile lint -f "${REPO_DIR}/policies/mailroom-gmail-profile.yaml"
openshell profile import -f "${REPO_DIR}/policies/mailroom-gmail-profile.yaml" || true
openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
openshell provider create \
  --name mailroom-gmail \
  --type mailroom-gmail-api \
  --credential "MAILROOM_GMAIL_TOKEN=${MOCK_TOKEN}"

echo "=== [7/7] Creating OpenShell sandbox '${SANDBOX_NAME}' ==="
openshell sandbox delete "${SANDBOX_NAME}" >/dev/null 2>&1 || true
nohup openshell sandbox create \
  --name "${SANDBOX_NAME}" \
  --from pierre-mailroom:latest \
  --policy "${HOME}/.config/openshell/policies/mailroom-policy.yaml" \
  --provider mailroom-gmail \
  --no-auto-providers \
  --no-tty \
  -- sleep infinity \
  >"${HOME}/.local/state/openshell/sandbox-create.log" 2>&1 < /dev/null &

for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 2
  if openshell sandbox list | grep -q "${SANDBOX_NAME}.*Ready"; then
    break
  fi
done
openshell sandbox list
echo ""
echo "Setup complete! Start the Command Deck + OpenClaw with:"
echo "  bash scripts/setup_openclaw.sh"
echo "  bash scripts/setup_cron_and_launch.sh"
echo "Or run the full 13-probe red-team + rotation verification with:"
echo "  bash scripts/run_demo.sh"
