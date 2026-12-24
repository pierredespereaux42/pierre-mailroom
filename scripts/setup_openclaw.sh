#!/usr/bin/env bash
# Zero-sudo, user-space OpenClaw 2026.12.17 + @openclaw/openshell-sandbox setup on any Linux device.
# Works 100% locally with Ollama (:11434) / vLLM / llama.cpp (:8000) or any cloud provider in openclaw.json.

set -euo pipefail

NODE_DIR="${HOME}/.local/node"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "=== [1/4] Installing user-space Node.js 24 LTS (ARM64/x64) into ${NODE_DIR} ==="
ARCH_RAW="$(uname -m)"
case "${ARCH_RAW}" in
  aarch64|arm64) NARCH="arm64" ;;
  x86_64|amd64)  NARCH="x64" ;;
  *) echo "Unsupported arch: ${ARCH_RAW}" >&2; exit 1 ;;
esac

NEED_NODE=1
if [[ -x "${NODE_DIR}/bin/node" ]]; then
  CUR_MAJOR="$("${NODE_DIR}/bin/node" -p 'process.versions.node.split(".")[0]')"
  if [[ "${CUR_MAJOR}" -ge 24 ]]; then
    NEED_NODE=0
  fi
fi

if [[ "${NEED_NODE}" -eq 1 ]]; then
  TAR_NAME="$(curl -fsSL https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt | grep "linux-${NARCH}\.tar\.xz$" | awk '{print $2}' | head -n 1)"
  echo "Downloading ${TAR_NAME}..."
  TMP_DIR="$(mktemp -d)"
  curl -fLsS -o "${TMP_DIR}/node.tar.xz" "https://nodejs.org/dist/latest-v24.x/${TAR_NAME}"
  rm -rf "${NODE_DIR}"
  mkdir -p "${NODE_DIR}"
  tar -xJf "${TMP_DIR}/node.tar.xz" -C "${NODE_DIR}" --strip-components=1
  rm -rf "${TMP_DIR}"
fi

export PATH="${NODE_DIR}/bin:${HOME}/.local/bin:${PATH}"
node -v
npm -v

echo "=== [2/4] Installing OpenClaw 2026.12.17 & @openclaw/openshell-sandbox ==="
npm install -g openclaw@2026.12.17
openclaw --version
openclaw plugins install @openclaw/openshell-sandbox

echo "=== [3/4] Writing ~/.openclaw/openclaw.json (backing up existing config, substituting paths) & validating ==="
mkdir -p "${HOME}/.openclaw"
if [[ -f "${HOME}/.openclaw/openclaw.json" ]]; then
  BAK="${HOME}/.openclaw/openclaw.json.bak.$(date +%Y%m%d_%H%M%S)"
  cp "${HOME}/.openclaw/openclaw.json" "${BAK}"
  echo "Backed up existing ~/.openclaw/openclaw.json -> ${BAK}"
fi
sed -e "s|__HOME__|${HOME}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" "${REPO_DIR}/openclaw/openclaw.json" > "${HOME}/.openclaw/openclaw.json"
openclaw doctor --generate-gateway-token >/dev/null 2>&1 || true
openclaw config validate || true

echo "=== [4/4] Checking local LLM endpoint (optional — edit ~/.openclaw/openclaw.json for any model provider) ==="
if curl -sf http://127.0.0.1:11434/v1/models >/dev/null 2>&1; then
  echo "Detected local Ollama OpenAI-compatible endpoint on 127.0.0.1:11434:"
  curl -fsS http://127.0.0.1:11434/v1/models && echo ""
elif curl -sf http://127.0.0.1:8000/v1/models >/dev/null 2>&1; then
  echo "Detected local vLLM / llama.cpp endpoint on 127.0.0.1:8000:"
  curl -fsS http://127.0.0.1:8000/v1/models && echo ""
else
  echo "No local LLM detected on 127.0.0.1:11434 (Ollama) or :8000 (vLLM) — start Ollama (e.g. 'ollama pull qwen2.5:7b') or configure any cloud provider in ~/.openclaw/openclaw.json."
fi
echo "OpenClaw + OpenShell plugin setup complete!"
