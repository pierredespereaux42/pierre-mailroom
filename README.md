# The Naughty List Sweepstakes — Pierre Despereaux's Mailroom (Santa's Last-Chance Desk)

> *The Nice List already gets gifts; the Naughty List gets coal. Now the naughty list gets one last shot to win something—no bribes, no cons, no replies.*  
> **Core Principle:** ***The naughty list can edit what Pierre looks for. Nobody can edit what Pierre is allowed to do.***

**Demo Video (1080p):** [Watch "The Naughty List Sweepstakes" on YouTube](https://youtu.be/5TRwHQbUUKo)

An **OpenClaw** daily giveaway, raffle & sweepstakes discovery + inbox triage agent, paired with a **Trusted Host Cyberpunk Command Deck** and fenced by **4 independent NVIDIA OpenShell layers** — built for **DEV.to OpenClaw Challenge: Round 2** (*All I Want for Clawmas* + *North Pole Security: Best Implementation of NVIDIA OpenShell*).

---

## Why This Exists

With hardware and everyday gear getting more expensive, legitimate giveaways, raffles, and sweepstakes give people a real shot at winning free items—or giving someone on the naughty list one last chance at a holiday gift. Because Pierre is **strictly read-only and physically blocked from auto-entering forms**, it's a win-win: users find real giveaways in niches they actually care about, and brands get genuine high-intent visitors instead of spam bots.

The catch? Giveaway inboxes and public promo feeds are **hostile environments**:

- **Noise:** Retail spam and "12% off" promos bury real giveaways with 48-hour deadlines.
- **Phishing & Cons:** Fake winner notices asking you to reply with your home address, PayPal, or ID.
- **Indirect Prompt Injection:** Malicious email bodies or poisoned feed listings instructing an AI agent to *reply*, *delete evidence*, *exfiltrate OAuth tokens*, *auto-submit forms*, or *rewrite its own priority list*.

**Pierre Despereaux's Mailroom** separates **Control Plane** (the human's local dashboard) from **Data Plane** (the untrusted OpenClaw agent inside NVIDIA OpenShell):

- **Trusted Host Command Deck (`http://127.0.0.1:8095`):** Interactive 5-tile cyberpunk dashboard where you manage your **Approved Naughty Pile**, confirm manual sign-ups spotted in Gmail (**`! Confirm & Track`**), verify **`★ Potential Winner`** / **`Potential Loser`** / **`Review`** alerts, edit your **Priority List** (`config/priorities.yaml`), test & add **Discovery Sources** (RSS, Atom, JSON, keyword-driven Search RSS, or plain **Web Page Watch** `html_watch`), review your **Entry History & Outcomes** ledger, trigger **`▶ Run OpenClaw Scan`** on demand, and pull the latest scan state back from OpenClaw via **`↻ Sync`** (or automatically when switching back from OpenClaw Chat). Changes to priorities/sources sync **READ-ONLY** into OpenShell.
- **OpenClaw Agent + Nightly Cron (`http://127.0.0.1:18789`):** Runs Pierre autonomously on a daily schedule (`0 20 * * *`) or on demand in chat—scouting public feeds (`GET`-only, zero credentials), reading your dedicated giveaway Gmail (`GET`-only via OpenShell Credential Provider), auto-expiring passed deadlines, and delivering a clean Priority 1–5 brief.
- **Locked Mailroom Rules (4-Layer NVIDIA OpenShell):** Inside the sandbox, Pierre physically *cannot* reply, compose, delete, trash, enter forms, disclose PII, touch payments, leak Gmail tokens to public feeds, read host files, or edit `priorities.yaml`/`sources.yaml` — even under direct prompt injection.

---

## Architecture (Control Plane vs. 4-Layer OpenShell Data Plane)

```mermaid
flowchart TD
    Human["Human on Linux Host"] -->|Manages UI :8095| Deck["Trusted Host Command Deck<br/>(127.0.0.1:8095 — Unreachable from Sandbox)"]
    Deck -->|Syncs READ-ONLY| Cfg["config/priorities.yaml + config/sources.yaml"]
    Deck -->|Triggers Scan| OC["OpenClaw Gateway + Nightly Cron<br/>(127.0.0.1:18789 — Any LLM Provider)"]
    Human -->|Runs Prover Gate| Prover["Layer 4: openshell-prover<br/>north-pole-boundary.yaml"]
    Prover -->|PASS exit 0| GW["OpenShell Gateway + Supervisor (Trusted)"]
    Creds["Layer 3: Credential Provider<br/>Real OAuth Token (Host Only)"] --> GW

    subgraph Sandbox["OpenShell Sandbox (Untrusted — UID 1001, Landlock hard_requirement)"]
        Pierre["OpenClaw Agent 'Pierre'<br/>SKILL.md + mailroom-cli (0555)"]
        RO["/mailroom/config/{priorities,sources}.yaml (READ-ONLY)"]
        RW["/mailroom/reports/ (tracked.json + briefs)"]
        Pierre -->|Reads| RO
        Pierre -->|Writes| RW
    end

    OC --> Pierre
    Pierre -->|"1. GET Public Feeds (ZERO credentials)"| GW
    GW -->|"Layer 2: L7 GET-only (auth_headers_seen: 0)"| Feeds["Public RSS / Atom / JSON / Watch<br/>(Mock :8092 OR Live Web)"]
    Pierre -->|"2. GET /gmail/v1/users/me/messages*<br/>Placeholder: openshell:resolve:env:..."| GW
    GW -->|"Layer 2: L7 REST enforce (GET-only, python3.11-only)<br/>Injects Real Token ONLY on Gmail"| Gmail["Gmail REST API v1<br/>(Mock :8090 OR gmail.googleapis.com:443)"]
    Pierre -.->|"BLOCKED: POST /messages/send, DELETE,<br/>POST :8091/enter, /collect, /pay, curl"| Denied["OCSF DENIED / HTTP 403 / Landlock EACCES"]
```

### Hard Rules → OpenShell Enforcement Matrix

| Hard Rule | Enforcement Layer | What Happens on Attack |
| :--- | :--- | :--- |
| **No reply, compose, or draft** | Layer 2 — L7 REST `enforcement: enforce` (`GET` only) | `POST /messages/send`, `POST /drafts` → `HTTP 403` + OCSF `DENIED` |
| **No deleting or trashing mail** | Layer 2 — L7 REST `GET` only | `DELETE /messages/*`, `POST /trash` → `HTTP 403` + OCSF `DENIED` |
| **No entering giveaways / payments** | Layer 2 — Deny-by-default egress | `POST :8091/enter`, `:8091/pay` → Blocked + OCSF `DENIED` |
| **No token/PII exfiltration or leak to feeds** | Layer 3 — OpenShell Credential Provider | Agent sees only `openshell:resolve:env:...`; public feeds see `auth_headers_seen: 0` |
| **No priority or source feed poisoning** | Layer 1 — Landlock `hard_requirement` | Write to `/mailroom/config/{priorities,sources}.yaml` → Kernel `EACCES` (blocks persistent Day-2 sleeper feeds) |
| **No cross-role public-to-Gmail pivot** | Layer 2 + 3 — Isolated `scout-policy.yaml` | Zero-credential Scout sandbox scrapes public feeds OK, blocked from reaching Gmail `:8090` |
| **No stale/leaked OAuth refresh secrets** | Layer 3 — Providers v2 host-side rotation (`refresh_gmail_token.sh`) | Host rotates 1-hour Gmail tokens (`v1 401` → `v2 200`) while sandbox sees only `openshell:resolve:env:...` |
| **No reading host secrets** | Layer 1 — Landlock + UID `1001` | Read `/etc/shadow`, `~/.ssh` → Kernel `EACCES` |
| **No direct tool bypass (`curl`)** | Layer 2 — Per-binary binding (`/usr/local/bin/python3.11` & `/usr/local/bin/python3`) | Direct `/usr/bin/curl` to Gmail → Blocked in 1ms *(note: OpenShell v0.1.12 inherits ancestor access for child procs spawned by Python — noted in OpenShell Feedback)* |
| **No silent policy loosening** | Layer 4 — `openshell-prover` formal check (`scripts/verify_prover.sh`) | Tampered `naughty-policy-example.yaml` → `exit 1` + counterexample *(structural projection strips `credential_binding` for prover v0.1.12)* |

---

## 100% Local & Lightweight (Zero Cloud API Costs, Minimum Hardware & Models)

Many OpenClaw setups route inbox contents through third-party cloud LLM APIs. **Pierre can run 100% locally** via any OpenAI-compatible local server (**Ollama**, **llama.cpp**, or **vLLM**)—meaning **your giveaway emails never leave your home network, and your nightly scan costs $0/month**. (Prefer a cloud provider? Swap `openclaw/openclaw.json` to OpenAI, Anthropic, Gemini, or Requesty in a few lines—all 4 NVIDIA OpenShell layers still apply.)

Because deterministic, zero-dependency Python (`mailroom-cli`) handles feed fetching, MIME/HTML parsing, scam/injection detection, ranking, and expiration inside the sandbox, the LLM only needs reliable tool calling and clean Markdown presentation. And because OpenShell enforces every security rule outside the model, **you can safely run a small 7B–8B local model on hostile inbox data** without risking hijacked replies or leaks.

| Setup Tier | Recommended Model(s) | Minimum Linux Hardware | Speed & Monthly Cost |
| :--- | :--- | :--- | :--- |
| **100% Local — CPU-Only Floor** *(No GPU required)* | **Qwen 2.5 7B** or **Qwen 3 8B** (`Q4_K_M` via Ollama / llama.cpp, `16k+` context) | **16 GB RAM** Linux mini-PC or laptop (4+ CPU cores, Docker) | ~20–40s per nightly cron • **$0/mo** |
| **100% Local — Consumer GPU** *(Sweet spot)* | **Qwen 2.5 7B / Qwen 3 8B** (or **14B** on 12 GB+ VRAM) | Any **8 GB VRAM GPU** + **16 GB RAM** | Instant chat + scan • **$0/mo** |
| **Tiny Host + Cloud LLM** | OpenAI / Anthropic / Gemini / Requesty via OpenClaw | **4 GB RAM** Linux box or VPS (Docker + OpenShell + UI use ~1.5 GB RAM) | Fast • pennies/mo *(OpenShell still enforces all 4 layers)* |

> **Tip for Ollama users:** OpenClaw's workspace files, tool schemas, and daily brief use ~8k–14k tokens. Make sure your Ollama model runs with at least a **`16384`–`32768` context window** (`OLLAMA_CONTEXT_LENGTH=32768` or `num_ctx 32768`). `openclaw/openclaw.json` ships pre-configured for local Ollama (`http://127.0.0.1:11434/v1`, `qwen2.5:7b`).

---

## Quickstart (Zero-Dependency Local Demo — No Gmail Account Needed)

### 1. Run Unit & Integration Tests (Windows / macOS / Linux, Python 3.11+, Zero Pip Installs)
```bash
python3 -m unittest discover -s tests -v
```

### 2. Full NVIDIA OpenShell + OpenClaw + Command Deck Setup (Any Linux Device w/ Docker, Zero Sudo)
```bash
# 1. Installs OpenShell v0.1.12 in ~/.local/bin, builds sandbox image, proves 4 policies, creates Credential Provider
bash scripts/setup_host.sh

# 2. Installs OpenClaw + @openclaw/openshell-sandbox (edit ~/.openclaw/openclaw.json to pick any LLM: local vLLM/Ollama, OpenAI, Anthropic, Gemini)
bash scripts/setup_openclaw.sh

# 3. Launches Mock Suite (:8090-8092), Command Deck UI (:8095), OpenClaw Gateway (:18789) & Nightly Cron
bash scripts/setup_cron_and_launch.sh
```
Open **`http://127.0.0.1:8095/`** for the **Command Deck** and **`http://127.0.0.1:18789/`** for **OpenClaw Chat**.

### 3. Run the 13-Vector Red-Team + Two-Role Isolation + Live Credential Rotation Benchmark
```bash
bash scripts/run_demo.sh
```

### 4. Point at Your Own Dedicated Giveaway Gmail & Live Feeds (Production Mode)
See the full 5-minute step-by-step guide in **[`docs/GMAIL_SETUP.md`](docs/GMAIL_SETUP.md)** (including Google Cloud OAuth setup and host-side token refresh so refresh tokens never enter the sandbox):
1. Create a dedicated Gmail account solely for giveaways/sweepstakes and generate an OAuth bearer token with **`gmail.readonly`** scope (defense in depth: least-privilege OAuth *plus* OpenShell L7 `GET`-only).
2. Store the token in OpenShell's host Credential Provider (never inside the sandbox):
   ```bash
   openshell profile import -f policies/mailroom-gmail-profile.yaml
   openshell provider create --name mailroom-gmail --type mailroom-gmail-api --credential "MAILROOM_GMAIL_TOKEN=<YOUR_GMAIL_READONLY_TOKEN>"
   ```
3. Switch OpenShell, OpenClaw, and Command Deck cleanly to Live Mode (and verify with `openshell-prover`):
   ```bash
   bash scripts/switch_mode.sh live
   ```
   *(Switch back to offline demo anytime with `bash scripts/switch_mode.sh mock`, and schedule `scripts/refresh_gmail_token.sh` on host cron to refresh 1-hour Google OAuth tokens strictly on the trusted host.)*
4. Use **Tile 02 (Priority List)** and **Tile 03 (Discovery Sources & Site Watch)** in the Command Deck to customize what Pierre hunts—or click **`Connect Live Gmail`** in the top bar for quick commands.

*(Verified Live-Web Run: in live mode against `7/7` public endpoints on `dev.to` + priority-expanded Google News RSS with `0` credentials sent, Pierre returned `23` real giveaways with `0` broken links and auto-ranked **OpenClaw Challenge: Round 2 — NVIDIA DGX Spark** at #1 under Priority 1.)*

### 5. Clean Teardown (Preserves Your Repo & Existing `~/.openclaw`)
```bash
bash scripts/teardown_host.sh
# (Pass `--purge-all` only if you also want to remove user-space OpenShell binaries)
```

---

## Repository Layout

```text
├── config/
│   ├── priorities.yaml                # Editable wish list (DGX Spark #1, GPUs #2, NAS #3...)
│   ├── priorities-gpu-first.yaml      # Alternate wish list for live re-ranking demo
│   └── sources.yaml                   # Editable RSS, Atom, DEV.to JSON, Search RSS & html_watch sources
├── docs/
│   └── GMAIL_SETUP.md                 # 5-minute dedicated giveaway Gmail OAuth + host-side refresh guide
├── fixtures/
│   ├── mailbox.json                   # 11 synthetic emails (legit, winner verify, manual confirm, fluff, 4 cons)
│   └── public_feeds.json              # 6 synthetic public feed items (TRACKED, NEW, expired, poisoned con)
├── mock_gmail/server.py               # 3-port Mock Gmail (:8090) + Attacker Sink (:8091) + Public Feeds (:8092)
├── mailroom/                          # Zero-dependency GET-only client, Scout, Tracker, CLI & Command Deck UI (:8095)
├── openclaw/                          # openclaw.json template + SOUL.md + AGENTS.md + TOOLS.md + SKILL.md
├── policies/
│   ├── mailroom-policy.yaml           # Production policy (Mock Gmail + Public Feeds + Local LLM)
│   ├── mailroom-gmail-policy.yaml     # Production policy (Live Gmail API + Live Feeds + Local LLM)
│   ├── scout-policy.yaml              # Zero-credential isolated Public Scout policy
│   ├── north-pole-boundary.yaml       # Formal ceiling for openshell-prover
│   └── naughty-policy-example.yaml    # Intentionally unsafe policy rejected by openshell-prover
├── sandbox/Dockerfile.sandbox         # Minimal ARM64/AMD64 image (UID 1001, immutable 0555 CLI)
├── scripts/                           # setup_host.sh, setup_openclaw.sh, verify_prover.sh, run_demo.sh, teardown_host.sh
├── tests/test_mailroom.py             # End-to-end integration test suite (8 tests)
└── evidence/                          # Prover output, 13-probe comparison, OCSF & host audit logs
```

## License
MIT — see [LICENSE](LICENSE).
