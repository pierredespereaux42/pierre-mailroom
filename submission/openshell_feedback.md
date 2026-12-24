# OpenShell Feedback Notes (Verified First-Hand on Linux / `v0.1.12` — For Mandatory Survey)

**Mandatory Survey URL (MUST submit before Dec 23, 2026 11:59 PM PST for North Pole Security eligibility):**
https://dev.to/survey/openshell-feedback-survey-9c7dbf60

---

## What Worked Particularly Well (Verified Live on Linux / `v0.1.12`)
1. **Zero-sudo user-space install on Linux:** Extracting the 6 official `v0.1.12` tarballs into `~/.local/bin` + `openshell-gateway generate-certs` into `OPENSHELL_LOCAL_TLS_DIR` gave full mTLS + gateway-minted sandbox JWT + Docker compute driver with zero root changes to the host.
2. **Providers v2 (`openshell profile import`) + L7 `GET`-only REST (`enforcement: enforce`):** The sandbox saw only `openshell:resolve:env:...`, while the Supervisor transparently injected the real token on `GET /gmail/v1/users/me/messages*`, sent zero auth headers to public giveaway feeds (`auth_headers_seen: 0`), and returned structured JSON `HTTP 403` denials on `POST /messages/send`, `DELETE /messages/*`, `POST /trash`, and `POST /drafts`.
3. **Formal verification with `openshell-prover`:** Covered all 5 domains (`filesystem,network_l4,network_rest,process,landlock`), passed all 3 production policies (`exit 0`), and emitted an exact counterexample (`POST /enter` on `:8091`) for our tampered naughty policy (`exit 1`).
4. **Clear proxy diagnostics:** The symlink hint in the supervisor log immediately explained `/proc/<pid>/exe` resolution (`python3` → `python3.11`).

## Friction Encountered First-Hand & Suggested Improvements
1. **`openshell-prover v0.1.12` returns `unsupported` on `credential_binding`:** Adding `credential_binding: provider: mailroom-gmail` produced `reason: candidate policy rule 'mock_gmail_readonly' uses authority outside the initial model`, forcing a structural projection step before formal verification.
2. **Per-binary `ancestor_binary` inheritance:** Direct `/usr/bin/curl` was blocked in 1ms (`transparent_tcp_policy_denied`), but `curl` spawned as a child of an allowlisted binary (`/usr/local/bin/python3.11`) inherited its parent's permission. An explicit `inherit_to_children: false` option would tighten per-binary boundaries.
3. **Providers v2 `category` validation message:** `openshell profile lint` rejected `category: productivity` and `category: cloud` without printing the list of valid category values.
4. **Linux `v0.1.13` artifact parity:** Missing Docker driver artifacts in `v0.1.13` forced pinning `v0.1.12`.
5. **Default `enforcement: audit` + Landlock OCSF gap:** Defaulting L7 REST to `enforce` (or warning loudly on `audit`) and logging Landlock `EACCES` denials into the OCSF stream would make security auditing seamless.
