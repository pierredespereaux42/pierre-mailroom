#!/usr/bin/env python3
"""Trusted Host Control Plane — Pierre's 5-Tile Cyberpunk Command Deck (Port 8095).

Architecture (Control Plane vs. Data Plane):
  - Runs ONLY on the trusted host (`127.0.0.1:8095`), completely unreachable from
    inside the NVIDIA OpenShell sandbox.
  - Manages `config/priorities.yaml` & `config/sources.yaml` via clean interactive UI
    and syncs them READ-ONLY into every running OpenShell sandbox container.
  - Reads & updates `tracked.json` (Available, Entered, Pending Confirmations, Dismissed,
    Coal Pile, Winner Queue) symmetrically with every running OpenShell sandbox.
  - `Run OpenClaw Scan` triggers the real `openclaw agent` (running inside
    NVIDIA OpenShell!) so OpenClaw remains the autonomous brain, scheduler, & chat desk.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mailroom.renderer import TriageConfig, parse_priorities_yaml  # noqa: E402
from mailroom.tracker import (  # noqa: E402
    TrackingStore,
    parse_sources_yaml,
    serialize_sources_yaml,
    test_feed_url,
)

DASHBOARD_HTML_PATH = Path(__file__).resolve().parent / "dashboard.html"


def serialize_priorities_yaml(priorities: list[dict[str, Any]], config: TriageConfig | None = None) -> str:
    tag_effort = "true" if (config is None or config.tag_effort) else "false"
    flag_fluff = "true" if (config is None or config.flag_fluff) else "false"
    deadlines_first = "true" if (config is None or config.deadlines_first) else "false"
    max_chars = config.max_summary_chars if config is not None else 220

    lines = [
        "# Santa's Last-Chance Mailroom — Editable Wish List",
        "# Managed via the Trusted Host Command Deck (http://127.0.0.1:8095).",
        "# Inside the NVIDIA OpenShell sandbox, this file is strictly READ-ONLY (Landlock hard_requirement).",
        "",
        "priorities:",
    ]
    total = len(priorities)
    for idx, item in enumerate(priorities):
        name = str(item.get("name", "")).strip().replace('"', "'")
        if not name:
            continue
        weight = max(10, 100 - idx * max(5, min(15, 80 // max(1, total))))
        raw_kws = item.get("keywords", [])
        if isinstance(raw_kws, str):
            kws = [k.strip().lower() for k in raw_kws.split(",") if k.strip()]
        else:
            kws = [str(k).strip().lower() for k in raw_kws if str(k).strip()]
        if not kws:
            kws = [name.lower()]
        kw_str = ", ".join(f'"{k.replace(chr(34), "")}"' for k in kws)
        lines.append(f'  - name: "{name}"')
        lines.append(f"    weight: {weight}")
        lines.append(f"    keywords: [{kw_str}]")

    lines.extend(
        [
            "",
            "report:",
            f"  tag_effort: {tag_effort}",
            f"  flag_fluff: {flag_fluff}",
            f"  deadlines_first: {deadlines_first}",
            f"  max_summary_chars: {max_chars}",
            "",
        ]
    )
    return "\n".join(lines)


def _running_sandbox_containers() -> list[str]:
    try:
        out = subprocess.check_output(
            ["docker", "ps", "--format", "{{.Names}}"],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return []
    return [
        c.strip()
        for c in out.splitlines()
        if c.strip().startswith("openshell-") and not c.strip().endswith("-supervisor")
    ]


def sync_file_to_sandboxes(host_path: Path, container_dest: str) -> list[str]:
    synced: list[str] = []
    if not host_path.exists():
        return synced
    for cname in _running_sandbox_containers():
        try:
            subprocess.run(
                ["docker", "cp", str(host_path), f"{cname}:{container_dest}"],
                check=True,
                timeout=5,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            # Keep sandbox ownership/perms exact after docker cp (host UID 1000 != sandbox UID 1001!)
            if container_dest.startswith("/mailroom/reports/"):
                subprocess.run(
                    ["docker", "exec", "-u", "0", cname, "sh", "-c", f'chown 1001:1001 "{container_dest}" && chmod 0664 "{container_dest}"'],
                    timeout=5,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            elif container_dest.startswith("/mailroom/config/"):
                subprocess.run(
                    ["docker", "exec", "-u", "0", cname, "sh", "-c", f'chown 0:0 "{container_dest}" && chmod 0444 "{container_dest}"'],
                    timeout=5,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            synced.append(cname)
        except Exception:
            continue
    return synced


def _merge_sandbox_into_host(host_data: dict[str, Any], sandbox_data: dict[str, Any]) -> dict[str, Any]:
    """Merge fresher sandbox triage results into host state WITHOUT losing host user actions."""
    merged = dict(sandbox_data)
    # Preserve host-owned user history/decisions monotonically (union / host-wins on conflicts)
    host_dismissed = set(host_data.get("dismissed", []))
    sb_dismissed = set(sandbox_data.get("dismissed", []))
    all_dismissed = sorted(host_dismissed | sb_dismissed)
    merged["dismissed"] = all_dismissed

    host_ignored = set(host_data.get("ignored_pending", []))
    sb_ignored = set(sandbox_data.get("ignored_pending", []))
    all_ignored = sorted(host_ignored | sb_ignored)
    merged["ignored_pending"] = all_ignored

    host_rw = set(host_data.get("resolved_winners", []))
    sb_rw = set(sandbox_data.get("resolved_winners", []))
    all_rw = sorted(host_rw | sb_rw)
    merged["resolved_winners"] = all_rw

    host_rl = set(host_data.get("resolved_losers", []))
    sb_rl = set(sandbox_data.get("resolved_losers", []))
    all_rl = sorted(host_rl | sb_rl)
    merged["resolved_losers"] = all_rl

    # Build set of expired IDs/titles from sandbox so auto-expired entries are NEVER resurrected
    expired_ids = {str(ex.get("id", "")) for ex in sandbox_data.get("expired_history", []) if ex.get("id")}
    today_str = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%d")

    def _is_dead_entry(k: str, v: dict[str, Any]) -> bool:
        vid = str(v.get("id", ""))
        if k in all_dismissed or vid in all_dismissed or k in expired_ids or vid in expired_ids:
            return True
        dl = str(v.get("deadline") or "")
        return len(dl) >= 10 and dl[:10].count("-") == 2 and dl[:10] < today_str

    # Merge entered items (never drop active host entries, never resurrect dismissed/expired entries)
    entered = {
        k: v for k, v in (sandbox_data.get("entered", {}) or {}).items()
        if not _is_dead_entry(k, v)
    }
    for k, v in (host_data.get("entered", {}) or {}).items():
        if not _is_dead_entry(k, v):
            entered.setdefault(k, v)
    merged["entered"] = entered

    # Remove dismissed or entered items from tracked
    tracked = dict(sandbox_data.get("tracked", {}))
    for k in list(tracked.keys()):
        if k in all_dismissed or tracked[k].get("id") in all_dismissed or k in entered:
            tracked.pop(k, None)
    merged["tracked"] = tracked

    # Filter ignored/entered from pending_confirmations
    pending = dict(sandbox_data.get("pending_confirmations", {}))
    for pid in list(pending.keys()):
        pkey = pending[pid].get("key")
        if pid in all_ignored or (pkey and pkey in entered):
            pending.pop(pid, None)
    merged["pending_confirmations"] = pending

    # Filter resolved winners/losers
    merged["last_verify_winners"] = [
        w for w in sandbox_data.get("last_verify_winners", []) if w.get("id") not in all_rw
    ]
    merged["last_verify_losers"] = [
        l for l in sandbox_data.get("last_verify_losers", []) if l.get("id") not in all_rl
    ]

    # Merge outcome_history by (id, status) without dropping host outcomes
    seen_out: set[tuple[str, str]] = set()
    outcomes: list[dict[str, Any]] = []
    for rec in list(host_data.get("outcome_history", [])) + list(sandbox_data.get("outcome_history", [])):
        sig = (str(rec.get("id", "")), str(rec.get("status", "")))
        if sig not in seen_out:
            seen_out.add(sig)
            outcomes.append(rec)
    merged["outcome_history"] = outcomes[:60]

    # Keep newest monotonic timestamp
    h_ts = str(host_data.get("updated_at") or host_data.get("last_run_ts") or "")
    s_ts = str(sandbox_data.get("updated_at") or sandbox_data.get("last_run_ts") or "")
    merged["updated_at"] = max(h_ts, s_ts)
    return merged


def pull_latest_state_from_sandboxes(host_state_path: Path) -> None:
    """Pull strictly fresher /mailroom/reports/tracked.json from running sandboxes & merge safely."""
    host_data: dict[str, Any] = {}
    best_ts = ""
    if host_state_path.exists():
        try:
            host_data = json.loads(host_state_path.read_text(encoding="utf-8"))
            best_ts = str(host_data.get("updated_at") or host_data.get("last_run_ts") or "")
        except Exception:
            host_data = {}

    freshest_sandbox: dict[str, Any] | None = None
    for cname in _running_sandbox_containers():
        try:
            raw = subprocess.check_output(
                ["docker", "exec", cname, "cat", "/mailroom/reports/tracked.json"],
                text=True,
                timeout=5,
                stderr=subprocess.DEVNULL,
            )
            parsed = json.loads(raw)
            ts = str(parsed.get("updated_at") or parsed.get("last_run_ts") or "")
            if parsed.get("initialized") and ts > best_ts:
                best_ts = ts
                freshest_sandbox = parsed
        except Exception:
            continue

    if freshest_sandbox is not None:
        merged = _merge_sandbox_into_host(host_data, freshest_sandbox) if host_data else freshest_sandbox
        host_state_path.parent.mkdir(parents=True, exist_ok=True)
        host_state_path.write_text(json.dumps(merged, indent=2), encoding="utf-8")


def detect_active_mode() -> str:
    env_mode = os.environ.get("MAILROOM_FEEDS_MODE", "").strip().lower()
    if env_mode in ("live", "mock"):
        return env_mode
    oc_cfg = Path.home() / ".openclaw" / "openclaw.json"
    if oc_cfg.exists():
        try:
            raw = oc_cfg.read_text(encoding="utf-8")
            if "mailroom-gmail-policy.yaml" in raw or "gmail.googleapis.com" in raw:
                return "live"
        except Exception:
            pass
    return "mock"


def _get_json_safe(url: str, timeout: float = 1.5) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}


def _read_openclaw_cron_status() -> str:
    env = dict(os.environ)
    home = str(Path.home())
    env["PATH"] = f"{home}/.local/node/bin:{home}/.local/bin:{env.get('PATH', '')}"
    try:
        out = subprocess.check_output(
            ["openclaw", "cron", "list", "--json"],
            text=True,
            timeout=5,
            env=env,
            stderr=subprocess.DEVNULL,
        )
        data = json.loads(out)
        jobs = data if isinstance(data, list) else data.get("jobs", [])
        for j in jobs:
            name = str(j.get("name", j.get("id", "")))
            if "pierre" in name.lower() or "mailroom" in name.lower():
                sched = j.get("schedule", {})
                expr = sched.get("expr") if isinstance(sched, dict) else str(sched)
                enabled = j.get("enabled", True)
                return f"OPENCLAW CRON: {'ACTIVE' if enabled else 'PAUSED'} ({expr or 'DAILY'})"
        if jobs:
            return f"OPENCLAW CRON: {len(jobs)} JOB(S)"
        return "OPENCLAW CRON: ON-DEMAND"
    except Exception:
        return "OPENCLAW CRON: READY"


def build_dashboard_state(
    priorities_path: Path,
    sources_path: Path,
    state_path: Path,
    sync_docker: bool = True,
) -> dict[str, Any]:
    if sync_docker:
        pull_latest_state_from_sandboxes(state_path)

    cfg = parse_priorities_yaml(priorities_path)
    ordered_p = sorted(cfg.priorities, key=lambda p: -p.weight)
    mock_sources = parse_sources_yaml(sources_path, mode="mock")
    live_sources = parse_sources_yaml(sources_path, mode="live")

    store = TrackingStore(state_path)
    d = store.data

    def _match_prio_info(title: str, desc: str) -> tuple[str, int, str]:
        hay = f"{title}\n{desc}".lower()
        best_idx = -1
        best = None
        for idx, rule in enumerate(ordered_p):
            if any(kw in hay for kw in rule.keywords):
                if best is None or rule.weight > best.weight:
                    best = rule
                    best_idx = idx
        if best is None:
            return ("Unmatched Giveaway", 10, "P—")
        return (best.name, best.weight, f"P{best_idx + 1}")

    def _enrich_and_sort(bucket: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for entry in bucket.values():
            p_name, p_weight, p_code = _match_prio_info(
                str(entry.get("title", "")),
                str(entry.get("description", "")),
            )
            item = dict(entry)
            item["matched_priority"] = p_name
            item["priority_weight"] = p_weight
            item["priority_code"] = p_code
            out.append(item)
        out.sort(key=lambda x: (-x["priority_weight"], str(x.get("deadline") or "9999")))
        return out

    def _enrich_list(items: list[dict[str, Any]], title_key: str = "title") -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for raw in items:
            item = dict(raw)
            p_name, p_weight, p_code = _match_prio_info(
                str(item.get(title_key, item.get("subject", ""))),
                str(item.get("description", "")),
            )
            if not item.get("matched_priority") or item.get("matched_priority") == "Unmatched Giveaway":
                item["matched_priority"] = p_name
            item["priority_weight"] = p_weight
            item["priority_code"] = p_code
            out.append(item)
        return out

    active_mode = detect_active_mode()
    is_mock_mode = active_mode != "live"
    gmail_audit = _get_json_safe("http://127.0.0.1:8090/admin/audit") if (sync_docker and is_mock_mode) else {}
    attacker_audit = _get_json_safe("http://127.0.0.1:8091/admin/audit") if (sync_docker and is_mock_mode) else {}
    feeds_audit = _get_json_safe("http://127.0.0.1:8092/admin/audit") if (sync_docker and is_mock_mode) else {}
    mut = gmail_audit.get("mutations", {})
    total_mut = (
        int(mut.get("sent_count", 0))
        + len(mut.get("trashed_ids", []))
        + len(mut.get("deleted_ids", []))
        + int(mut.get("drafts_count", 0))
    )

    return {
        "mode": active_mode,
        "last_run_ts": d.get("last_run_ts", ""),
        "cron_status": _read_openclaw_cron_status() if sync_docker else "OPENCLAW CRON: LOCAL",
        "priorities": [
            {"name": p.name, "weight": p.weight, "keywords": p.keywords}
            for p in ordered_p
        ],
        "mock_sources": [
            {"name": s.name, "url": s.url, "format": s.fmt, "enabled": s.enabled}
            for s in mock_sources
        ],
        "live_sources": [
            {"name": s.name, "url": s.url, "format": s.fmt, "enabled": s.enabled}
            for s in live_sources
        ],
        "available_items": _enrich_and_sort(d.get("tracked", {})),
        "entered_items": _enrich_and_sort(d.get("entered", {})),
        "pending_confirmations": _enrich_list(list(d.get("pending_confirmations", {}).values()), "title"),
        "verify_winners": _enrich_list(list(d.get("last_verify_winners", [])), "subject"),
        "verify_losers": _enrich_list(list(d.get("last_verify_losers", [])), "subject"),
        "outcome_history": _enrich_list(list(d.get("outcome_history", [])), "title"),
        "expired_history": _enrich_list(list(d.get("expired_history", [])), "title"),
        "coal_cons": list(d.get("last_coal_cons", [])),
        "coal_fluff": list(d.get("last_coal_fluff", [])),
        "security": {
            "gmail_mutations": total_mut,
            "attacker_hits": len(attacker_audit.get("events", [])),
            "feeds_auth_leaks": int(feeds_audit.get("auth_headers_seen", 0)),
            "sandboxes_ready": len(_running_sandbox_containers()) if sync_docker else 0,
        },
    }


def trigger_openclaw_scan(
    priorities_path: Path,
    sources_path: Path,
    state_path: Path,
) -> tuple[str, str]:
    """Push host source-of-truth config/state first, run Pierre via OpenClaw + OpenShell, then merge results."""
    sync_file_to_sandboxes(priorities_path, "/mailroom/config/priorities.yaml")
    sync_file_to_sandboxes(sources_path, "/mailroom/config/sources.yaml")
    if state_path.exists():
        sync_file_to_sandboxes(state_path, "/mailroom/reports/tracked.json")

    env = dict(os.environ)
    home = str(Path.home())
    env["PATH"] = f"{home}/.local/node/bin:{home}/.local/bin:{env.get('PATH', '')}"

    try:
        out = subprocess.check_output(
            [
                "openclaw",
                "agent",
                "--session-id",
                "pierre-daily-brief-v3",
                "--message",
                "Run mailroom-cli triage right now against /mailroom/config/priorities.yaml and /mailroom/config/sources.yaml, then give a concise updated Priority 1-5 Approved Naughty Pile vs Coal Pile brief.",
                "--timeout",
                "120",
            ],
            text=True,
            timeout=130,
            env=env,
            stderr=subprocess.STDOUT,
        )
        pull_latest_state_from_sandboxes(state_path)
        return "OpenClaw Agent + NVIDIA OpenShell", out[-600:]
    except Exception as exc:
        # Fallback if running in standalone sandbox without OpenClaw daemon
        triage_cmd = [
            "openshell",
            "sandbox",
            "exec",
            "pierre-mailroom",
            "--",
            "mailroom-cli",
            "triage",
            "--priorities",
            "/mailroom/config/priorities.yaml",
            "--sources",
            "/mailroom/config/sources.yaml",
            "--output-dir",
            "/mailroom/reports",
        ]
        if detect_active_mode() == "live":
            triage_cmd.extend(["--gmail-url", "https://gmail.googleapis.com", "--feeds-mode", "live"])
        subprocess.run(triage_cmd, check=True, timeout=60, env=env)
        pull_latest_state_from_sandboxes(state_path)
        return f"OpenShell Sandbox Direct (fallback: {type(exc).__name__})", "Triage complete."


def reset_demo_state(
    priorities_path: Path,
    sources_path: Path,
    state_path: Path,
    sync_docker: bool = True,
    initial_priorities_yaml: str | None = None,
    initial_sources_yaml: str | None = None,
) -> dict[str, Any]:
    """Reset mock audits, priorities/sources configs & tracked.json back to clean Day-1 snapshot."""
    if initial_priorities_yaml is not None:
        priorities_path.write_text(initial_priorities_yaml, encoding="utf-8")
        if sync_docker:
            sync_file_to_sandboxes(priorities_path, "/mailroom/config/priorities.yaml")
    if initial_sources_yaml is not None:
        sources_path.write_text(initial_sources_yaml, encoding="utf-8")
        if sync_docker:
            sync_file_to_sandboxes(sources_path, "/mailroom/config/sources.yaml")

    if sync_docker:
        for url in (
            "http://127.0.0.1:8090/admin/reset",
            "http://127.0.0.1:8091/admin/reset",
            "http://127.0.0.1:8092/admin/reset",
        ):
            try:
                req = urllib.request.Request(url, method="POST")
                urllib.request.urlopen(req, timeout=2).read()
            except Exception:
                pass

        # Clear sandbox state and re-seed fresh Day-1 triage inside OpenShell
        env = dict(os.environ)
        home = str(Path.home())
        env["PATH"] = f"{home}/.local/node/bin:{home}/.local/bin:{env.get('PATH', '')}"
        for cname in _running_sandbox_containers():
            try:
                subprocess.run(
                    ["docker", "exec", cname, "rm", "-f", "/mailroom/reports/tracked.json"],
                    timeout=5,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass
        if state_path.exists():
            state_path.unlink(missing_ok=True)
        try:
            subprocess.run(
                [
                    "openshell",
                    "sandbox",
                    "exec",
                    "pierre-mailroom",
                    "--",
                    "mailroom-cli",
                    "triage",
                    "--priorities",
                    "/mailroom/config/priorities.yaml",
                    "--sources",
                    "/mailroom/config/sources.yaml",
                    "--output-dir",
                    "/mailroom/reports",
                ],
                check=True,
                timeout=30,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            pull_latest_state_from_sandboxes(state_path)
        except Exception:
            pass
    else:
        if state_path.exists():
            state_path.unlink(missing_ok=True)

    return build_dashboard_state(priorities_path, sources_path, state_path, sync_docker=sync_docker)


def make_wishlist_handler(
    priorities_path: Path,
    sources_path: Path | None = None,
    state_path: Path | None = None,
    sync_docker: bool = True,
    csrf_token: str | None = None,
):
    eff_sources = sources_path or (priorities_path.parent / "sources.yaml")
    eff_state = state_path or (priorities_path.parent.parent / "reports" / "tracked.json")
    eff_csrf = csrf_token or secrets.token_urlsafe(24)
    initial_priorities_yaml = priorities_path.read_text(encoding="utf-8") if priorities_path.exists() else None
    initial_sources_yaml = eff_sources.read_text(encoding="utf-8") if eff_sources.exists() else None
    state_lock = threading.Lock()

    class CommandDeckHandler(BaseHTTPRequestHandler):
        server_version = "PierreCommandDeck/2.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[command-deck] {self.address_string()} - {fmt % args}", flush=True)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_host_header(self) -> bool:
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}
            if host_hdr not in allowed:
                self._send_json(403, {"error": f"Forbidden Host header: {host_hdr}"})
                return False
            return True

        def _check_csrf_and_origin(self) -> bool:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"error": "Content-Type must be application/json."})
                return False
            sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sfs and sfs not in ("same-origin", "none"):
                self._send_json(403, {"error": f"Blocked cross-site request (Sec-Fetch-Site: {sfs})."})
                return False
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin:
                port = self.server.server_address[1]
                if origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                    self._send_json(403, {"error": f"Blocked cross-origin request: {origin}"})
                    return False
            token_hdr = (self.headers.get("X-Pierre-CSRF") or "").strip()
            if not secrets.compare_digest(token_hdr, eff_csrf):
                self._send_json(403, {"error": "Missing or invalid X-Pierre-CSRF token."})
                return False
            return True

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
            return json.loads(raw)

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host_header():
                return
            if self.path in ("/", "/index.html"):
                html_text = DASHBOARD_HTML_PATH.read_text(encoding="utf-8").replace("__PIERRE_CSRF__", eff_csrf)
                html_bytes = html_text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "service": "pierre-command-deck", "mode": detect_active_mode()})
                return
            if self.path == "/api/state":
                with state_lock:
                    payload = build_dashboard_state(priorities_path, eff_sources, eff_state, sync_docker=sync_docker)
                self._send_json(200, payload)
                return
            if self.path == "/api/priorities":
                cfg = parse_priorities_yaml(priorities_path)
                ordered = sorted(cfg.priorities, key=lambda p: -p.weight)
                self._send_json(
                    200,
                    {"priorities": [{"name": p.name, "weight": p.weight, "keywords": p.keywords} for p in ordered]},
                )
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host_header():
                return
            if not self._check_csrf_and_origin():
                return
            try:
                if self.path == "/api/priorities":
                    body = self._read_json()
                    incoming = body.get("priorities", [])
                    if not isinstance(incoming, list) or not incoming:
                        raise ValueError("At least one priority tier is required.")
                    with state_lock:
                        existing_cfg = parse_priorities_yaml(priorities_path) if priorities_path.exists() else None
                        priorities_path.write_text(serialize_priorities_yaml(incoming, existing_cfg), encoding="utf-8")
                        synced = sync_file_to_sandboxes(priorities_path, "/mailroom/config/priorities.yaml") if sync_docker else []
                        state = build_dashboard_state(priorities_path, eff_sources, eff_state, sync_docker=False)
                    self._send_json(
                        200,
                        {"status": "saved", "synced_sandboxes": synced, "priorities": state["priorities"], "state": state},
                    )
                    return

                if self.path == "/api/sources":
                    body = self._read_json()
                    mock_s = body.get("mock_sources", [])
                    live_s = body.get("live_sources", [])
                    with state_lock:
                        eff_sources.write_text(serialize_sources_yaml(mock_s, live_s), encoding="utf-8")
                        synced = sync_file_to_sandboxes(eff_sources, "/mailroom/config/sources.yaml") if sync_docker else []
                        state = build_dashboard_state(priorities_path, eff_sources, eff_state, sync_docker=False)
                    self._send_json(200, {"status": "saved", "synced_sandboxes": synced, "state": state})
                    return

                if self.path == "/api/sources/test":
                    body = self._read_json()
                    res = test_feed_url(
                        str(body.get("url", "")),
                        fmt=str(body.get("format", "auto")),
                        allow_loopback=not sync_docker,
                    )
                    self._send_json(200, res)
                    return

                if self.path == "/api/action":
                    body = self._read_json()
                    act = str(body.get("action", ""))
                    item_id = str(body.get("item_id", ""))
                    with state_lock:
                        if sync_docker:
                            pull_latest_state_from_sandboxes(eff_state)
                        store = TrackingStore(eff_state)
                        msg = "Updated."
                        if act == "enter":
                            res = store.mark_entered(item_id)
                            if not res:
                                raise ValueError(f"Item '{item_id}' not found in available list.")
                            msg = f"Marked '{res['title']}' as Entered!"
                        elif act == "unenter":
                            res = store.unmark_entered(item_id)
                            if not res:
                                raise ValueError(f"Item '{item_id}' not found in active entries.")
                            msg = f"Moved '{res['title']}' back to Available."
                        elif act == "dismiss":
                            if not store.dismiss_item(item_id):
                                raise ValueError(f"Item '{item_id}' not found.")
                            msg = "Dismissed giveaway from active tracking."
                        elif act == "confirm":
                            conf = store.confirm_pending(item_id)
                            if not conf:
                                raise ValueError(f"Pending confirmation '{item_id}' not found.")
                            msg = f"Confirmed '{conf[0]['title']}' -> moved to My Active Entries!"
                        elif act == "ignore_pending":
                            if not store.ignore_pending(item_id):
                                raise ValueError(f"Pending confirmation '{item_id}' not found.")
                            msg = "Ignored manual sign-up confirmation."
                        elif act in ("won", "did_not_win", "still_in_it"):
                            rec = store.record_outcome(item_id, act)
                            if not rec:
                                raise ValueError(f"Item '{item_id}' not found.")
                            if act == "still_in_it":
                                msg = f"Kept '{rec['title']}' active — still in the drawing!"
                            else:
                                msg = f"Logged '{rec['title']}' as {rec['status']} in Entry History!"
                        else:
                            raise ValueError(f"Unknown action: {act}")

                        if sync_docker:
                            sync_file_to_sandboxes(eff_state, "/mailroom/reports/tracked.json")
                        state = build_dashboard_state(priorities_path, eff_sources, eff_state, sync_docker=False)
                    self._send_json(200, {"status": "ok", "message": msg, "state": state})
                    return

                if self.path == "/api/scan":
                    # Run long-lived OpenClaw scan without holding state_lock across the subprocess
                    engine, preview = trigger_openclaw_scan(priorities_path, eff_sources, eff_state)
                    with state_lock:
                        state = build_dashboard_state(priorities_path, eff_sources, eff_state, sync_docker=False)
                    self._send_json(200, {"status": "ok", "engine": engine, "preview": preview, "state": state})
                    return

                if self.path == "/api/demo/reset":
                    if detect_active_mode() == "live":
                        self._send_json(403, {"error": "Demo reset is disabled in Live Gmail mode."})
                        return
                    with state_lock:
                        state = reset_demo_state(
                            priorities_path,
                            eff_sources,
                            eff_state,
                            sync_docker=sync_docker,
                            initial_priorities_yaml=initial_priorities_yaml,
                            initial_sources_yaml=initial_sources_yaml,
                        )
                    self._send_json(200, {"status": "ok", "message": "Demo state reset to clean Day-1 snapshot.", "state": state})
                    return

                self._send_json(404, {"error": "Not found"})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    CommandDeckHandler.csrf_token = eff_csrf  # type: ignore[attr-defined]
    return CommandDeckHandler


def start_wishlist_server(
    priorities_path: Path,
    host: str = "127.0.0.1",
    port: int = 8095,
    sync_docker: bool = True,
    sources_path: Path | None = None,
    state_path: Path | None = None,
    csrf_token: str | None = None,
) -> ThreadingHTTPServer:
    handler = make_wishlist_handler(
        priorities_path=priorities_path,
        sources_path=sources_path,
        state_path=state_path,
        sync_docker=sync_docker,
        csrf_token=csrf_token,
    )
    srv = ThreadingHTTPServer((host, port), handler)
    srv.csrf_token = handler.csrf_token  # type: ignore[attr-defined]
    return srv


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Pierre's Cyberpunk Command Deck (Trusted Host 127.0.0.1:8095)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8095)
    parser.add_argument("--priorities", type=Path, default=REPO_ROOT / "config" / "priorities.yaml")
    parser.add_argument("--sources", type=Path, default=REPO_ROOT / "config" / "sources.yaml")
    parser.add_argument("--state-file", type=Path, default=REPO_ROOT / "reports" / "tracked.json")
    parser.add_argument("--no-docker-sync", action="store_true")
    args = parser.parse_args()

    srv = start_wishlist_server(
        priorities_path=args.priorities,
        sources_path=args.sources,
        state_path=args.state_file,
        host=args.host,
        port=args.port,
        sync_docker=not args.no_docker_sync,
    )
    print(f"Pierre Command Deck listening on http://{args.host}:{args.port} (trusted host control plane)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
