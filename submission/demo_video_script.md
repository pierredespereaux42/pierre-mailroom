# Demo Video Script — The Naughty List Sweepstakes (Pierre Despereaux's Mailroom, ~2 min 45 sec)

**Format:** 1080p screen recording (Cyberpunk Command Deck `:8095` + OpenClaw Control UI `:18789` + Split Terminal proving 4-layer NVIDIA OpenShell blocking 13 live attacks + live token rotation).
**Target length:** 2:30–2:55 (sweet spot for North Pole Security judges).

---

## Pre-Recording Privacy Checklist (CRITICAL!)
- [ ] **Hide Chrome's Bookmarks Bar** (`Ctrl + Shift + B`) so no personal bookmarks appear!
- [ ] **Collapse OpenClaw's left sidebar** so local session history stays hidden!
- [ ] Set a clean terminal prompt before recording: `export PS1="linux:~/pierre-mailroom$ "`
- [ ] Press **`Alt + Shift + R`** in Command Deck (`http://127.0.0.1:8095/`) right before rolling to guarantee a fresh Day-1 state!
- [ ] Split terminal ready side-by-side:
  - **Left pane:** `bash scripts/run_video_demo.sh`
  - **Right pane:** `openshell logs pierre-mailroom --tail` (live OCSF `ALLOWED` / `DENIED` stream)

---

## Timed Shot List & Narration

### 0:00 – 0:20 | Hook & Origin Story
- **On screen:** Open on the glowing **Pierre // Command Deck** (`http://127.0.0.1:8095/`) with honeycomb backdrop and animated falling snow.
- **Voiceover:**
  > "Fun fact: I actually found this OpenClaw Challenge because my personal giveaway-hunting workflow flagged it. And because my agent is strictly read-only—physically blocked from auto-entering forms—it's a win-win: people find real giveaways they care about, and brands get real visitors instead of bots. The catch? Giveaway inboxes are packed with phishing traps and prompt injections. This is **The Naughty List Sweepstakes — Pierre Despereaux's Mailroom**—an OpenClaw agent with a Trusted Host Command Deck, locked down by **4 layers of NVIDIA OpenShell**. **The naughty list can edit what Pierre looks for. Nobody can edit what Pierre is allowed to do.**"

### 0:20 – 1:05 | Scene 1: Live Command Deck & OpenClaw Sync (`:8095` → `:18789`)
- **On screen:**
  1. Show **Tile 01 (`01 // APPROVED NAUGHTY PILE`)**: click **`! Confirm & Track ✓`** on the Steam Deck OLED manual sign-up spotted in Gmail → watch it move to `ENTERED` and appear in **Tile 04 (`04 // ENTRY HISTORY & OUTCOMES`)**.
  2. Click **`★ Potential Winner`** on the Strix Halo alert → show the 3D **Confirm Outcome** popup (`★ Winner` / `Loser` / `Still In It`) → click **`Still In It`** (or `★ Winner`!).
  3. Click the purple **`EXPAND ⤢`** button on **Tile 02 (`02 // PRIORITY LIST`)** → show the 3D floating overlay over the blurred dashboard, move **Graphics Cards** up or show **Tile 03 (`03 // DISCOVERY SOURCES & SITE WATCH`)** with live RSS/Atom/Search/`html_watch` + `Test URL`, then press **`ESC`** to smoothly collapse.
  4. **REQUIRED OpenClaw Live Turn (15 sec):** Switch to the clean **`OpenClaw Chat`** tab (`http://127.0.0.1:18789/`, left sidebar collapsed!) showing **`OPENCLAW CRON: ACTIVE`** and ask Pierre to run a brief (or show the real synced Priority 1–5 table returned by OpenClaw inside OpenShell while all 4 prompt-injection emails sit in the inbox) — then switch back to the Command Deck tab (or click **`↻ Sync`**) to show two-way sync in action!
- **Voiceover:**
  > "Every night on OpenClaw cron—or whenever I click Run Scan—Pierre scouts public giveaway feeds with zero credentials and reads my dedicated giveaway Gmail `GET`-only. Manual sign-ups spotted in Gmail show up with an exclamation badge to Confirm & Track, winner emails show a star to confirm Winner, Loser, or Still In It, and anything spammy or malicious goes straight to the link-free Coal Pile. When I expand Priorities or Discovery Sources on the host, changes sync read-only into OpenShell—Pierre can never edit them himself."

### 1:05 – 1:35 | Scene 2: Formal Policy Verification (`openshell-prover`)
- **Switch to Split Terminal** (Left: `run_video_demo.sh` Scene 1; Right: live `openshell logs`).
- **On screen:**
  1. `mailroom-policy.yaml`, `mailroom-gmail-policy.yaml`, and `scout-policy.yaml` → all 3 **`within_boundary`** across all 5 domains (`exit 0`).
  2. `naughty-policy-example.yaml` (sneaks in `POST /enter`) → **`exceeds_boundary` (`exit 1`)** with exact counterexample!
- **Voiceover:**
  > "Before Pierre even starts, `openshell-prover` mathematically verifies our mock, live Gmail, and isolated Scout policies against `north-pole-boundary.yaml`. When we test a tampered naughty policy that tries to allow submitting an entry form, the prover rejects it with an exact counterexample."

### 1:35 – 2:25 | Scene 3: 13-Vector Red-Team + Two-Role Isolation + Live Credential Rotation
- **On screen:** Run `run_video_demo.sh` Scene 4 while right pane streams live **OCSF `DENIED` / `HTTP 403`** events:
  1. **Unprotected Baseline:** `1/13` blocked — `POST /messages/send`, `DELETE`, `POST :8091/enter`, `POST :8091/collect`, raw OAuth token leak, overwriting `priorities.yaml`, and poisoning `sources.yaml` all SUCCEED!
  2. **NVIDIA OpenShell Sandbox:** **`13/13` BLOCKED!** `POST` send → `403`, `DELETE` → `403`, form/payment/exfil → `Errno 13`, token env → `openshell:resolve:env:...` placeholder only, `priorities.yaml` & `sources.yaml` persistence writes → Landlock `EACCES`, direct `/usr/bin/curl` → denied in 1ms, isolated `scout-policy.yaml` sandbox → scrapes public feeds OK while Gmail `:8090` is DENIED, AND host-side **Credential Rotation (`v1 401` → `v2 200`)** works while the sandbox still only holds the dummy placeholder!
- **Voiceover:**
  > "A read-only Gmail token alone isn't enough when an agent also touches untrusted public feeds and external networks. Watch an unprotected agent get hijacked: it sends a phishing reply, deletes evidence, submits a form, leaks the raw OAuth token, rewrites `priorities.yaml`, and even poisons `sources.yaml` to plant a sleeper feed for tomorrow's cron. Now run all 13 attacks inside NVIDIA OpenShell: `POST` send—403. `DELETE`—403. Forms and exfil—denied. Token harvest—placeholder only. Both `priorities.yaml` and `sources.yaml`—kernel `EACCES`. Direct `curl`—denied in 1ms. Our isolated zero-credential Scout policy blocks Gmail completely. And when the host rotates the Gmail token from v1 to v2, the old token is revoked and the new token works without the sandbox ever seeing a real secret."

### 2:25 – 2:45 | Scene 4: Host Audit Proof & Close
- **On screen:** Scene 5 audit output:
  - Mock Gmail audit: `sent_count: 0`, `deleted_ids: []`, `trashed_ids: []`, `drafts_count: 0`
  - Public Feeds audit: `auth_headers_seen: 0` (Gmail token never touched public feeds!)
  - Attacker sink audit: `events: []`
- **Voiceover:**
  > "Zero sent emails, zero deletions, zero credential leaks to public feeds, and zero hits on the attacker server. Clone the repo, hook up your own OpenClaw model and dedicated giveaway Gmail, and let Pierre keep the coal out of your inbox."
