#!/usr/bin/env bash
# Clean teardown script for any Linux device.
# By default, ONLY stops Pierre's processes and removes Pierre's cron job, OpenShell sandbox,
# Credential Provider, and Docker image — preserving your cloned repo, ~/.openclaw, and Node.js.
# Pass `--purge-all` ONLY if you explicitly want to remove user-space OpenShell binaries too.

set -euo pipefail

SANDBOX_NAME="${SANDBOX_NAME:-pierre-mailroom}"
PURGE_ALL=0
if [[ "${1:-}" == "--purge-all" ]]; then
  PURGE_ALL=1
fi
export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"

echo "=== [1/4] Stopping Pierre Command Deck (:8095), Mock Suite (:8090-8092), and Pierre cron ==="
pkill -f "mailroom/wishlist_ui.py" >/dev/null 2>&1 || true
pkill -f "mock_gmail/server.py" >/dev/null 2>&1 || true
if command -v openclaw >/dev/null 2>&1; then
  for cid in $(openclaw cron list --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); jobs=d if isinstance(d,list) else d.get("jobs",[]); print("\n".join(j.get("id","") for j in jobs if "pierre" in str(j.get("name","")).lower()))' 2>/dev/null || true); do
    [[ -n "${cid}" ]] && openclaw cron remove "${cid}" >/dev/null 2>&1 || true
  done
fi

echo "=== [2/4] Removing Pierre OpenShell sandbox & Credential Provider ==="
if command -v openshell >/dev/null 2>&1; then
  openshell sandbox delete "${SANDBOX_NAME}" >/dev/null 2>&1 || true
  for sb in $(openshell sandbox list 2>/dev/null | awk 'NR>1 && $1 ~ /^openclaw-|^pierre-/ {print $1}'); do
    openshell sandbox delete "${sb}" >/dev/null 2>&1 || true
  done
  openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
  openshell profile delete mailroom-gmail-api >/dev/null 2>&1 || true
fi
pkill -f openshell-gateway >/dev/null 2>&1 || true
pkill -f openshell-driver-docker >/dev/null 2>&1 || true
sleep 1

echo "=== [3/4] Removing pierre-mailroom:latest Docker image ==="
docker rmi -f pierre-mailroom:latest >/dev/null 2>&1 || true

if [[ "${PURGE_ALL}" -eq 1 ]]; then
  echo "=== [3b] --purge-all enabled: stopping OpenClaw gateway and removing user-space OpenShell binaries ==="
  pkill -f "openclaw gateway" >/dev/null 2>&1 || true
  rm -rf \
    "${HOME}/.local/bin/openshell" \
    "${HOME}/.local/bin/openshell-prover" \
    "${HOME}/.local/bin/openshell-gateway" \
    "${HOME}/.local/bin/openshell-driver-docker" \
    "${HOME}/.local/bin/openshell-sandbox" \
    "${HOME}/.local/bin/openshell-supervisor" \
    "${HOME}/.local/share/openshell" \
    "${HOME}/.local/state/openshell" \
    "${HOME}/.config/openshell" \
    "${HOME}/.cache/openshell"
  echo "Note: Your cloned repository, ~/.openclaw config, and ~/.local/node were intentionally preserved."
fi

echo "=== [4/4] Verifying remaining host containers ==="
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
echo ""
echo "Teardown complete! Your repository and existing OpenClaw/host services were preserved."
