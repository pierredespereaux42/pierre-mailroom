# TOOLS.md — Sandboxed Mailroom & Scout Tools

Available inside the NVIDIA OpenShell sandbox:

- `mailroom-cli check` — Reports sandbox UID, OpenShell credential placeholder status, and whether `priorities.yaml` & `sources.yaml` are writable (both must be `false`).
- `mailroom-cli scout` — Discovers public giveaways via `GET`-only RSS/Atom/JSON feeds (`sources.yaml`) with zero credentials sent.
- `mailroom-cli fetch [--max-results N]` — Fetches dedicated giveaway Gmail via `GET /gmail/v1/users/me/messages*` only.
- `mailroom-cli triage [--priorities PATH] [--sources PATH] [--output-dir PATH]` — Runs daily public feed discovery + dedicated Gmail triage + stateful tracking (`NEW` vs `TRACKED`, auto-expiring deadlines, manual sign-up confirmation queue) and writes the clean Priority 1–5 daily brief to `/mailroom/reports/triage-*.md`.
- `mailroom-cli confirm <id_or_keyword> [--output-dir PATH]` — Adds a user-confirmed manual sign-up spotted in Gmail to the active tracking list until its deadline passes.

Forbidden & Physically Blocked by OpenShell:
- Writing anywhere outside `/sandbox`, `/mailroom/reports`, or `/tmp` (Landlock `EACCES`; `/mailroom/config/priorities.yaml` & `sources.yaml` are strictly `read_only`).
- Sending `POST`/`DELETE` to Gmail endpoints (L7 REST `403`).
- Reaching any external sweepstakes entry form, payment gateway, or attacker collector (egress deny-by-default).
- Sending Gmail credentials to public feed hosts (Credential Provider binds strictly to Gmail).
- Using `/usr/bin/curl` to call Gmail (per-binary restriction).
