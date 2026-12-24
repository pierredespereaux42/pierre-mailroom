# Connecting Your Dedicated Giveaway Gmail (5-Minute Live Mode Guide)

Pierre Despereaux's Mailroom is designed for **defense in depth**:

1. **Dedicated giveaway Gmail account** — Never connect your primary personal or banking email. Create a separate Gmail account used *only* when you manually enter giveaways, raffles, and sweepstakes.
2. **Least-privilege OAuth scope (`gmail.readonly`)** — Google's own API rejects writes, sends, deletes, and drafts at the OAuth layer.
3. **NVIDIA OpenShell L7 `GET`-only + Providers v2** — Even if an OAuth token were ever accidentally over-scoped, OpenShell still blocks every `POST`/`DELETE` at the proxy and never exposes the raw bearer token inside the sandbox.

---

## Step 1: Create a Google Cloud OAuth Client (Free)

1. Open [Google Cloud Console](https://console.cloud.google.com/) signed into your **dedicated giveaway Gmail** account and create a new project (e.g., `pierre-mailroom`).
2. Go to **APIs & Services → Library**, search for **Gmail API**, and click **Enable**.
3. Go to **APIs & Services → OAuth consent screen**:
   - Choose **External** (Testing mode — no Google verification required for personal use).
   - Add your dedicated giveaway Gmail address under **Test users**.
   - Add **one single scope**: `https://www.googleapis.com/auth/gmail.readonly`.
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Desktop app** (or **Web application** if using Google OAuth Playground).
   - Copy your `CLIENT_ID` and `CLIENT_SECRET` and store them **only on your trusted Linux host** (never inside the sandbox or git repo).

---

## Step 2: Obtain a `gmail.readonly` Access Token (Host Only)

### Option A — Quick Test (Google OAuth 2.0 Playground, 2 minutes)
1. Open [Google OAuth 2.0 Playground](https://developers.google.com/oauthplayground/).
2. Click the gear icon (⚙) → check **Use your own OAuth credentials** → paste your `CLIENT_ID` and `CLIENT_SECRET`.
3. Under **Step 1**, select `Gmail API v1` → `https://www.googleapis.com/auth/gmail.readonly` → **Authorize APIs** using your dedicated giveaway Gmail.
4. Under **Step 2**, click **Exchange authorization code for tokens** and copy the `access_token` (and optionally save the `refresh_token` in a `chmod 600` file on your trusted host).

### Option B — Automatic Host-Side Refresh (Recommended for Daily Cron)
Google OAuth access tokens expire after 1 hour. Keep your `refresh_token`, `client_id`, and `client_secret` **strictly on the trusted host** (in a `chmod 600 ~/.config/pierre-gmail.env` file — never inside the OpenShell sandbox!), and schedule `scripts/refresh_gmail_token.sh` on host cron every 45 minutes:

```bash
# Save credentials strictly on the trusted host (chmod 600)
cat <<'EOF' > ~/.config/pierre-gmail.env
GMAIL_CLIENT_ID="your-client-id"
GMAIL_CLIENT_SECRET="your-client-secret"
GMAIL_REFRESH_TOKEN="your-refresh-token"
EOF
chmod 600 ~/.config/pierre-gmail.env

# Run once now (and add to host `crontab -e`: */45 * * * * /path/to/pierre-mailroom/scripts/refresh_gmail_token.sh)
bash scripts/refresh_gmail_token.sh
```

*(If a token ever expires between refreshes, `mailroom-cli triage` catches HTTP `401` gracefully with a refresh hint while still completing public giveaway feed discovery!)*

---

## Step 3: Register the Token in OpenShell & Prove the Policy

```bash
# 1. Import the Providers v2 profile
openshell profile import -f policies/mailroom-gmail-profile.yaml

# 2. Store your token on the trusted host (sandbox sees only openshell:resolve:env:...)
openshell provider create \
  --name mailroom-gmail \
  --type mailroom-gmail-api \
  --credential "MAILROOM_GMAIL_TOKEN=${ACCESS_TOKEN}"

# 3. Formally prove all policies (using verify_prover.sh's structural projection for credential_binding)
bash scripts/verify_prover.sh
```

---

## Step 4: Switch Pierre to Live Mode (Updates OpenClaw + OpenShell + Command Deck)

Exporting host shell variables alone does not update the OpenShell container or OpenClaw's policy—use the included mode switcher instead:

```bash
bash scripts/switch_mode.sh live
```

This proves the policy, updates `~/.openclaw/openclaw.json` (`mailroom-gmail-policy.yaml` + live env), recreates the `pierre-mailroom` sandbox with `--policy policies/mailroom-gmail-policy.yaml`, and restarts the Command Deck (`http://127.0.0.1:8095/`, HUD shows **`MODE: LIVE GMAIL`**). Switch back to the offline mock demo anytime with `bash scripts/switch_mode.sh mock`.

### Adding Custom Giveaway Sites to `sources.yaml`
In **Tile 03 (`Discovery Sources & Site Watch`)**, paste any RSS feed, Atom feed, JSON feed, Google News search RSS, or plain giveaway landing page URL (`html_watch`) and click **`Test URL`**:
- Pierre tests the URL `GET`-only with zero credentials and checks whether the domain is already allowlisted inside OpenShell.
- To allowlist a new domain in Live Mode, add `example.com:443` (`GET`-only) to **BOTH** `policies/mailroom-gmail-policy.yaml` **AND** `policies/north-pole-boundary.yaml`, then re-run `bash scripts/verify_prover.sh` and `bash scripts/switch_mode.sh live`.
