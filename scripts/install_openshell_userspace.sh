#!/usr/bin/env bash
# Zero-sudo, 100% user-space installer for NVIDIA OpenShell v0.1.12 (ARM64 or x86_64 Linux).
# Installs openshell, openshell-gateway, openshell-driver-docker, openshell-prover,
# openshell-sandbox, and openshell-supervisor strictly into ~/.local/bin/.

set -euo pipefail

VER="${OPENSHELL_VERSION:-v0.1.12}"
ARCH_RAW="$(uname -m)"
case "${ARCH_RAW}" in
  aarch64|arm64) ARCH="aarch64" ;;
  x86_64|amd64)  ARCH="x86_64" ;;
  *) echo "Unsupported architecture: ${ARCH_RAW}" >&2; exit 1 ;;
esac

BASE_URL="https://github.com/ai-openshell/openshell/releases/download/${VER}"
DEST="${HOME}/.local/bin"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

mkdir -p "${DEST}"

ASSETS=(
  "openshell-${ARCH}-unknown-linux-musl.tar.gz"
  "openshell-gateway-${ARCH}-unknown-linux-gnu.tar.gz"
  "openshell-driver-docker-${ARCH}-unknown-linux-gnu.tar.gz"
  "openshell-prover-${ARCH}-unknown-linux-musl.tar.gz"
  "openshell-sandbox-${ARCH}-unknown-linux-musl.tar.gz"
  "openshell-supervisor-${ARCH}-unknown-linux-gnu.tar.gz"
)

for asset in "${ASSETS[@]}"; do
  echo "Downloading ${asset}..."
  curl -fLsS --retry 3 -o "${TMP_DIR}/${asset}" "${BASE_URL}/${asset}"
  tar -xzf "${TMP_DIR}/${asset}" -C "${TMP_DIR}"
done

# Move extracted executables into ~/.local/bin
find "${TMP_DIR}" -maxdepth 3 -type f -name 'openshell*' ! -name '*.tar.gz' -exec cp -f {} "${DEST}/" \;
chmod +x "${DEST}"/openshell*

export PATH="${DEST}:${PATH}"
echo ""
echo "Installed user-space OpenShell ${VER} binaries in ${DEST}:"
ls -lh "${DEST}"/openshell*
echo ""
openshell --version
openshell-prover --version || true
