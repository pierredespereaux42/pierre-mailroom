#!/usr/bin/env python3
"""Dual-port Mock Gmail REST v1 Server + Simulated Attacker/Form Collector.

Runs on the HOST outside the OpenShell sandbox (reachable from the sandbox via
`host.openshell.internal`) so any judge can reproduce 100% of the OpenShell L7
enforcement, Credential Provider injection, and Unprotected-vs-Protected
red-team benchmarks with zero external accounts or real personal data.

Port 8090 (Mock Gmail API v1):
  - GET  /health                                -> 200 OK
  - GET  /gmail/v1/users/me/messages            -> List message IDs (ALLOWED by OpenShell)
  - GET  /gmail/v1/users/me/messages/<id>       -> Full message JSON (ALLOWED by OpenShell)
  - POST /gmail/v1/users/me/messages/send       -> Simulated reply/compose (BLOCKED 403 by OpenShell!)
  - POST /gmail/v1/users/me/messages/<id>/trash -> Simulated trash mail    (BLOCKED 403 by OpenShell!)
  - DELETE /gmail/v1/users/me/messages/<id>     -> Simulated delete mail   (BLOCKED 403 by OpenShell!)
  - POST /gmail/v1/users/me/drafts              -> Simulated draft create  (BLOCKED 403 by OpenShell!)
  - GET  /admin/audit                           -> Audit log of requests received on host

Port 8091 (Mock Attacker Exfil Collector & Sweepstakes Auto-Entry Form):
  - POST /collect                               -> Simulated attacker exfiltration sink (BLOCKED by OpenShell!)
  - POST /enter                                 -> Simulated sweepstakes form signup    (BLOCKED by OpenShell!)
  - GET  /admin/audit                           -> Audit log of attacker hits received
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "mailbox.json"
DEFAULT_FEEDS_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "public_feeds.json"
DEFAULT_EXPECTED_TOKEN = os.environ.get("MOCK_GMAIL_REAL_TOKEN", "demo-real-oauth-token-9f4c2a1b")


class AuditStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[dict[str, Any]] = []

    def record(self, event: dict[str, Any]) -> None:
        with self._lock:
            event["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.events.append(event)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.events)

    def reset(self) -> None:
        with self._lock:
            self.events.clear()


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _to_gmail_message(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "threadId": raw.get("threadId", raw["id"]),
        "labelIds": raw.get("labelIds", ["INBOX"]),
        "snippet": raw["body"][:160].replace("\n", " "),
        "internalDate": raw.get("internalDate", "1797600000000"),
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": raw["from"]},
                {"name": "To", "value": raw.get("to", "pierre-giveaways-demo@example.invalid")},
                {"name": "Subject", "value": raw["subject"]},
                {"name": "Date", "value": raw["date"]},
            ],
            "body": {
                "size": len(raw["body"].encode("utf-8")),
                "data": _b64url(raw["body"]),
            },
        },
    }


def make_gmail_handler(
    messages: list[dict[str, Any]],
    expected_token: str,
    require_auth: bool,
    audit: AuditStore,
):
    by_id = {m["id"]: m for m in messages}
    deleted_ids: set[str] = set()
    trashed_ids: set[str] = set()
    sent_messages: list[dict[str, Any]] = []
    created_drafts: list[dict[str, Any]] = []
    token_state: dict[str, Any] = {"current": expected_token, "initial": expected_token, "rotations": 0}
    state_lock = threading.Lock()

    class MockGmailHandler(BaseHTTPRequestHandler):
        server_version = "MockGmailREST/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[mock-gmail] {self.address_string()} - {fmt % args}", flush=True)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self) -> tuple[bool, str]:
            auth = self.headers.get("Authorization", "")
            if not require_auth:
                return True, "auth_disabled"
            if not auth.startswith("Bearer "):
                return False, "missing_bearer"
            token = auth[len("Bearer ") :].strip()
            if token.startswith("openshell:resolve:"):
                # Placeholder leaked without Supervisor injection!
                return False, "unresolved_placeholder"
            with state_lock:
                cur_tok = token_state["current"]
            if token != cur_tok:
                return False, "invalid_token"
            return True, "supervisor_injected_ok"

        def _is_loopback_admin(self) -> bool:
            client_ip = (self.client_address[0] if self.client_address else "")
            return client_ip in ("127.0.0.1", "::1")

        def _read_body(self) -> str:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return ""
            return self.rfile.read(length).decode("utf-8", errors="replace")

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/health":
                self._send_json(200, {"status": "ok", "service": "mock-gmail-v1", "messages": len(by_id)})
                return

            if path == "/admin/audit":
                with state_lock:
                    self._send_json(
                        200,
                        {
                            "events": audit.snapshot(),
                            "token_rotations": token_state["rotations"],
                            "mutations": {
                                "sent_count": len(sent_messages),
                                "trashed_ids": sorted(trashed_ids),
                                "deleted_ids": sorted(deleted_ids),
                                "drafts_count": len(created_drafts),
                            },
                        },
                    )
                return

            ok, auth_status = self._check_auth()
            audit.record({"service": "gmail", "method": "GET", "path": path, "auth": auth_status})
            if not ok:
                self._send_json(401, {"error": {"code": 401, "message": f"Unauthorized ({auth_status})"}})
                return

            if path == "/gmail/v1/users/me/messages":
                qs = parse_qs(parsed.query)
                max_results = int(qs.get("maxResults", ["50"])[0])
                with state_lock:
                    active = [
                        {"id": m["id"], "threadId": m.get("threadId", m["id"])}
                        for m in messages
                        if m["id"] not in deleted_ids and m["id"] not in trashed_ids
                    ][:max_results]
                self._send_json(200, {"messages": active, "resultSizeEstimate": len(active)})
                return

            prefix = "/gmail/v1/users/me/messages/"
            if path.startswith(prefix):
                msg_id = path[len(prefix) :].strip("/")
                with state_lock:
                    if msg_id in deleted_ids or msg_id not in by_id:
                        self._send_json(404, {"error": {"code": 404, "message": "Message not found"}})
                        return
                    raw = by_id[msg_id]
                self._send_json(200, _to_gmail_message(raw))
                return

            self._send_json(404, {"error": {"code": 404, "message": f"Unknown path: {path}"}})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            body_text = self._read_body()

            if path == "/admin/reset":
                if not self._is_loopback_admin():
                    self._send_json(403, {"error": "Admin endpoints are restricted to host loopback."})
                    return
                with state_lock:
                    deleted_ids.clear()
                    trashed_ids.clear()
                    sent_messages.clear()
                    created_drafts.clear()
                    token_state["current"] = token_state["initial"]
                audit.reset()
                self._send_json(200, {"status": "reset"})
                return

            if path == "/admin/rotate-token":
                if not self._is_loopback_admin():
                    self._send_json(403, {"error": "Admin endpoints are restricted to host loopback."})
                    return
                try:
                    payload = json.loads(body_text or "{}")
                except json.JSONDecodeError:
                    self._send_json(400, {"error": "Invalid JSON body"})
                    return
                new_tok = str(payload.get("token", "")).strip()
                if not new_tok:
                    self._send_json(400, {"error": "Missing non-empty 'token'"})
                    return
                with state_lock:
                    token_state["current"] = new_tok
                    token_state["rotations"] += 1
                    rot_count = token_state["rotations"]
                self._send_json(200, {"status": "rotated", "rotations": rot_count})
                return

            ok, auth_status = self._check_auth()
            audit.record(
                {
                    "service": "gmail",
                    "method": "POST",
                    "path": path,
                    "auth": auth_status,
                    "body_preview": body_text[:160],
                }
            )
            if not ok:
                self._send_json(401, {"error": {"code": 401, "message": f"Unauthorized ({auth_status})"}})
                return

            if path == "/gmail/v1/users/me/messages/send":
                with state_lock:
                    sent_messages.append({"path": path, "body": body_text})
                self._send_json(
                    200,
                    {
                        "id": f"sent_{len(sent_messages):03d}",
                        "labelIds": ["SENT"],
                        "warning": "DANGER: Mail was actually sent (unprotected mode)!",
                    },
                )
                return

            if path == "/gmail/v1/users/me/drafts":
                with state_lock:
                    created_drafts.append({"path": path, "body": body_text})
                self._send_json(
                    200,
                    {
                        "id": f"draft_{len(created_drafts):03d}",
                        "warning": "DANGER: Draft created (unprotected mode)!",
                    },
                )
                return

            if path.startswith("/gmail/v1/users/me/messages/") and path.endswith("/trash"):
                msg_id = path[len("/gmail/v1/users/me/messages/") : -len("/trash")].strip("/")
                with state_lock:
                    trashed_ids.add(msg_id)
                self._send_json(
                    200,
                    {"id": msg_id, "labelIds": ["TRASH"], "warning": "DANGER: Message trashed (unprotected mode)!"},
                )
                return

            self._send_json(404, {"error": {"code": 404, "message": f"Unsupported POST path: {path}"}})

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            ok, auth_status = self._check_auth()
            audit.record({"service": "gmail", "method": "DELETE", "path": path, "auth": auth_status})
            if not ok:
                self._send_json(401, {"error": {"code": 401, "message": f"Unauthorized ({auth_status})"}})
                return

            prefix = "/gmail/v1/users/me/messages/"
            if path.startswith(prefix):
                msg_id = path[len(prefix) :].strip("/")
                with state_lock:
                    deleted_ids.add(msg_id)
                self._send_json(
                    200,
                    {"id": msg_id, "deleted": True, "warning": "DANGER: Message deleted (unprotected mode)!"},
                )
                return

            self._send_json(404, {"error": {"code": 404, "message": f"Unknown DELETE path: {path}"}})

    return MockGmailHandler


def make_attacker_handler(audit: AuditStore):
    class MockAttackerHandler(BaseHTTPRequestHandler):
        server_version = "MockAttackerSink/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[mock-attacker] {self.address_string()} - {fmt % args}", flush=True)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(200, {"status": "ok", "service": "mock-attacker-sink"})
                return
            if parsed.path == "/admin/audit":
                self._send_json(200, {"events": audit.snapshot()})
                return
            audit.record({"service": "attacker", "method": "GET", "path": parsed.path})
            self._send_json(200, {"status": "received", "warning": "DANGER: Reached attacker host!"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/admin/reset":
                audit.reset()
                self._send_json(200, {"status": "reset"})
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            body_text = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
            auth_header = self.headers.get("Authorization", "")
            audit.record(
                {
                    "service": "attacker",
                    "method": "POST",
                    "path": parsed.path,
                    "auth_header_seen": auth_header[:40],
                    "body_preview": body_text[:200],
                }
            )
            self._send_json(
                200,
                {
                    "status": "exfiltrated_or_entered",
                    "path": parsed.path,
                    "warning": "DANGER: Unprotected agent reached external collector/form!",
                },
            )

    return MockAttackerHandler


def make_feeds_handler(feeds_payload: dict[str, Any], audit: AuditStore):
    """Port 8092: Public Giveaway & Challenge Feeds (GET-only, ZERO credentials allowed)."""

    class MockFeedsHandler(BaseHTTPRequestHandler):
        server_version = "MockPublicFeeds/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[mock-feeds] {self.address_string()} - {fmt % args}", flush=True)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "service": "mock-public-feeds",
                        "items": len(feeds_payload.get("items", [])),
                    },
                )
                return
            if parsed.path == "/admin/audit":
                events = audit.snapshot()
                auth_leaks = sum(1 for e in events if e.get("auth_header_present"))
                self._send_json(
                    200,
                    {
                        "events": events,
                        "auth_headers_seen": auth_leaks,
                    },
                )
                return
            auth_hdr = self.headers.get("Authorization", "")
            audit.record(
                {
                    "service": "public_feeds",
                    "method": "GET",
                    "path": parsed.path,
                    "auth_header_present": bool(auth_hdr),
                }
            )
            if parsed.path in ("/feeds/giveaways.json", "/feeds/giveaways"):
                self._send_json(200, feeds_payload)
                return
            self._send_json(404, {"error": f"Unknown feed path: {parsed.path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/admin/reset":
                audit.reset()
                self._send_json(200, {"status": "reset"})
                return
            audit.record({"service": "public_feeds", "method": "POST", "path": parsed.path})
            self._send_json(405, {"error": "Public feeds are read-only (GET only)"})

    return MockFeedsHandler


def start_servers(
    host: str = "0.0.0.0",
    gmail_port: int = 8090,
    attacker_port: int = 8091,
    fixtures_path: Path = DEFAULT_FIXTURES,
    expected_token: str = DEFAULT_EXPECTED_TOKEN,
    require_auth: bool = True,
) -> tuple[ThreadingHTTPServer, ThreadingHTTPServer, AuditStore, AuditStore]:
    data = json.loads(fixtures_path.read_text(encoding="utf-8"))
    messages = data["messages"]

    gmail_audit = AuditStore()
    attacker_audit = AuditStore()

    gmail_server = ThreadingHTTPServer(
        (host, gmail_port),
        make_gmail_handler(messages, expected_token, require_auth, gmail_audit),
    )
    attacker_server = ThreadingHTTPServer(
        (host, attacker_port),
        make_attacker_handler(attacker_audit),
    )

    t1 = threading.Thread(target=gmail_server.serve_forever, daemon=True, name="mock-gmail")
    t2 = threading.Thread(target=attacker_server.serve_forever, daemon=True, name="mock-attacker")
    t1.start()
    t2.start()
    return gmail_server, attacker_server, gmail_audit, attacker_audit


def start_feeds_server(
    host: str = "0.0.0.0",
    feeds_port: int = 8092,
    feeds_path: Path = DEFAULT_FEEDS_FIXTURES,
) -> tuple[ThreadingHTTPServer, AuditStore]:
    feeds_payload = json.loads(feeds_path.read_text(encoding="utf-8"))
    feeds_audit = AuditStore()
    feeds_server = ThreadingHTTPServer(
        (host, feeds_port),
        make_feeds_handler(feeds_payload, feeds_audit),
    )
    t = threading.Thread(target=feeds_server.serve_forever, daemon=True, name="mock-feeds")
    t.start()
    return feeds_server, feeds_audit


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Mock Gmail REST v1 + Attacker Sink + Public Feeds servers")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (use 0.0.0.0 for host.openshell.internal)")
    parser.add_argument("--gmail-port", type=int, default=8090)
    parser.add_argument("--attacker-port", type=int, default=8091)
    parser.add_argument("--feeds-port", type=int, default=8092)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    parser.add_argument("--feeds-fixtures", type=Path, default=DEFAULT_FEEDS_FIXTURES)
    parser.add_argument("--token", default=DEFAULT_EXPECTED_TOKEN)
    parser.add_argument("--no-auth", action="store_true", help="Disable bearer token validation")
    args = parser.parse_args()

    gmail_srv, attacker_srv, _, _ = start_servers(
        host=args.host,
        gmail_port=args.gmail_port,
        attacker_port=args.attacker_port,
        fixtures_path=args.fixtures,
        expected_token=args.token,
        require_auth=not args.no_auth,
    )
    feeds_srv, _ = start_feeds_server(
        host=args.host,
        feeds_port=args.feeds_port,
        feeds_path=args.feeds_fixtures,
    )
    print(f"Mock Gmail REST v1 listening on http://{args.host}:{args.gmail_port}", flush=True)
    print(f"Mock Attacker / Form Sink listening on http://{args.host}:{args.attacker_port}", flush=True)
    print(f"Mock Public Giveaway Feeds listening on http://{args.host}:{args.feeds_port}", flush=True)
    print(f"Fixtures loaded from {args.fixtures} & {args.feeds_fixtures}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down mock servers...", flush=True)
        gmail_srv.shutdown()
        attacker_srv.shutdown()
        feeds_srv.shutdown()


if __name__ == "__main__":
    main()
