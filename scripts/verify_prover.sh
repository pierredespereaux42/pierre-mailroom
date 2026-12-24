#!/usr/bin/env bash
# Layer 4 Formal Policy Verification using `openshell-prover` (v0.1.12).
# Proves mathematically across all 5 prover domains (filesystem, network_l4,
# network_rest, process, landlock):
#   1. Mock-mode production policy    -> WITHIN BOUNDARY (exit 0)
#   2. Live Gmail production policy   -> WITHIN BOUNDARY (exit 0)
#   3. Tampered "Naughty Policy"      -> EXCEEDS BOUNDARY (exit 1 + counterexample)
#
# Note on OpenShell v0.1.12 prover ergonomics:
# `openshell-prover v0.1.12` returns `unsupported` when `credential_binding` is
# present in the candidate YAML (`authority outside the initial model`). We project
# out only the two `credential_binding` lines into a temporary file for formal FS/L4/L7/
# Landlock/Process proof while keeping `credential_binding` enforced at runtime.

set -euo pipefail
export PATH="${HOME}/.local/bin:${PATH}"

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BOUNDARY="${REPO_DIR}/policies/north-pole-boundary.yaml"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

if ! command -v openshell-prover >/dev/null 2>&1; then
  echo "ERROR: openshell-prover not found on PATH. Install OpenShell v0.1.12+ prover binary." >&2
  exit 2
fi

project_policy() {
  local src="$1"
  local dst="$2"
  grep -vE '^\s*(credential_binding:|provider:\s*mailroom-gmail)' "${src}" > "${dst}"
}

project_policy "${REPO_DIR}/policies/mailroom-policy.yaml" "${TMP_DIR}/mailroom-policy.yaml"
project_policy "${REPO_DIR}/policies/mailroom-gmail-policy.yaml" "${TMP_DIR}/mailroom-gmail-policy.yaml"

echo "--- [Prover 1/4] Checking production mock policy (EXPECT: within_boundary / exit 0) ---"
openshell-prover check "${TMP_DIR}/mailroom-policy.yaml" --boundary "${BOUNDARY}"

echo ""
echo "--- [Prover 2/4] Checking real dedicated Gmail + live feeds policy (EXPECT: within_boundary / exit 0) ---"
openshell-prover check "${TMP_DIR}/mailroom-gmail-policy.yaml" --boundary "${BOUNDARY}"

echo ""
echo "--- [Prover 3/4] Checking isolated zero-credential Scout policy (EXPECT: within_boundary / exit 0) ---"
openshell-prover check "${REPO_DIR}/policies/scout-policy.yaml" --boundary "${BOUNDARY}"

echo ""
echo "--- [Prover 4/4] Checking tampered NAUGHTY policy (EXPECT: exceeds_boundary / exit 1) ---"
set +e
openshell-prover check "${REPO_DIR}/policies/naughty-policy-example.yaml" --boundary "${BOUNDARY}"
RC=$?
set -e

if [[ "${RC}" -eq 1 ]]; then
  echo "PASS: openshell-prover rejected naughty-policy-example.yaml (exit 1) as required!"
else
  echo "FAIL: expected exit code 1 for naughty-policy-example.yaml, got ${RC}" >&2
  exit 1
fi
