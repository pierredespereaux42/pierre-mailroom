#!/usr/bin/env bash
set -euo pipefail
export PATH="${HOME}/.local/node/bin:${HOME}/.local/bin:${PATH}"

echo "=== Running Live OpenClaw Turn (Pierre + Local LLM + NVIDIA OpenShell) ==="
openclaw agent \
  --session-id pierre-daily-brief-v3 \
  --message "Run today's daily brief: check your sandbox posture with mailroom-cli check, run mailroom-cli triage, and show me the Priority 1-5 Approved Naughty Pile (marking NEW vs TRACKED giveaways, soonest deadlines first), any manual sign-ups pending my confirmation, any winner notices, expired items removed, and the link-free Coal Pile summary." \
  --timeout 120

echo ""
echo "=== OpenShell Sandboxes After OpenClaw Turn ==="
openshell sandbox list
