#!/usr/bin/env bash
# Host-Only Gmail OAuth Token Refresher (NEVER run inside the OpenShell sandbox!).
# Keeps client_id, client_secret, and refresh_token strictly on the trusted host,
# exchanges for a fresh 1-hour gmail.readonly access_token, and updates OpenShell's
# `mailroom-gmail` Credential Provider so Pierre's nightly cron never hits HTTP 401.
#
# Recommended host crontab (every 45 minutes):
#   */45 * * * * GMAIL_ENV_FILE=~/.config/pierre-gmail.env /path/to/pierre-mailroom/scripts/refresh_gmail_token.sh

set -euo pipefail
export PATH="${HOME}/.local/bin:${PATH}"

ENV_FILE="${GMAIL_ENV_FILE:-${HOME}/.config/pierre-gmail.env}"
if [[ -f "${ENV_FILE}" ]]; then
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
fi

: "${GMAIL_CLIENT_ID:?Set GMAIL_CLIENT_ID in environment or ${ENV_FILE}}"
: "${GMAIL_CLIENT_SECRET:?Set GMAIL_CLIENT_SECRET in environment or ${ENV_FILE}}"
: "${GMAIL_REFRESH_TOKEN:?Set GMAIL_REFRESH_TOKEN in environment or ${ENV_FILE}}"

ACCESS_TOKEN="$(curl -fsS -X POST https://oauth2.googleapis.com/token \
  -d "client_id=${GMAIL_CLIENT_ID}" \
  -d "client_secret=${GMAIL_CLIENT_SECRET}" \
  -d "refresh_token=${GMAIL_REFRESH_TOKEN}" \
  -d "grant_type=refresh_token" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")"

if openshell provider list 2>/dev/null | grep -q "mailroom-gmail"; then
  if ! openshell provider update mailroom-gmail --credential "MAILROOM_GMAIL_TOKEN=${ACCESS_TOKEN}" --wait >/dev/null 2>&1; then
    openshell provider delete mailroom-gmail >/dev/null 2>&1 || true
    openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=${ACCESS_TOKEN}"
  fi
else
  openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=${ACCESS_TOKEN}"
fi
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Refreshed host-side OpenShell provider 'mailroom-gmail'."
