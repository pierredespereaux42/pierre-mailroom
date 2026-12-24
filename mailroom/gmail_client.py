"""Dual-mode GET-only Gmail REST v1 client.

Works identically against:
  1. Local Mock Gmail REST Server (`http://host.openshell.internal:8090`) for 1-command judge repro
  2. Real Dedicated Giveaway Gmail Account (`https://gmail.googleapis.com`) via Google Gmail API v1

Authentication uses the `MAILROOM_GMAIL_TOKEN` environment variable.
Inside an NVIDIA OpenShell sandbox, `MAILROOM_GMAIL_TOKEN` is ONLY a safe placeholder
(`openshell:resolve:env:MAILROOM_GMAIL_TOKEN`). The trusted OpenShell Supervisor
transparently injects the real OAuth token only when requests target the approved
read-only Gmail host and method (`GET`).
"""

from __future__ import annotations

import base64
import html as html_mod
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

_BAD_HREF_RE = re.compile(
    r"(w3\.org|schemas\.|unsubscribe|optout|opt-out|manage-preferences|list-unsubscribe|"
    r"\.(?:png|jpe?g|gif|svg|ico|css|woff2?)(?:\?|$)|tracking|pixel|beacon)",
    re.I,
)
_HREF_RE = re.compile(r'<a\b[^>]*\bhref=["\'](https?://[^"\']+)["\']', re.I)


@dataclass(frozen=True)
class MailMessage:
    id: str
    subject: str
    sender: str
    date: str
    snippet: str
    body: str
    labels: list[str]


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad).decode("utf-8", errors="replace")


def _html_to_clean_text(raw_html: str) -> str:
    """Strip HTML/CSS from HTML-only Gmail parts while preserving primary http(s) giveaway links."""
    links: list[str] = []
    for m in _HREF_RE.finditer(raw_html or ""):
        href = html_mod.unescape(m.group(1)).strip()
        if href and not _BAD_HREF_RE.search(href) and href not in links:
            links.append(href)
            if len(links) >= 3:
                break
    cleaned = re.sub(r"<(script|style|head)[^>]*>.*?</\1>", " ", raw_html or "", flags=re.I | re.S)
    cleaned = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html_mod.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    if links and not any(lk in text for lk in links):
        text = f"{text}\n{links[0]}" if text else links[0]
    return text


def _collect_parts(payload: dict[str, Any], want_mime: str) -> list[str]:
    out: list[str] = []
    mime = str(payload.get("mimeType", "")).lower()
    data = (payload.get("body") or {}).get("data")
    if data and mime == want_mime:
        out.append(_decode_b64url(data))
    for part in payload.get("parts", []) or []:
        out.extend(_collect_parts(part, want_mime))
    return out


def _extract_body(payload: dict[str, Any]) -> str:
    # 1. Always prefer text/plain across the entire MIME tree
    plain_parts = _collect_parts(payload, "text/plain")
    if plain_parts:
        return "\n".join(p for p in plain_parts if p.strip()).strip()
    # 2. Fallback to text/html converted cleanly to plain text + primary non-tracking link
    html_parts = _collect_parts(payload, "text/html")
    if html_parts:
        return _html_to_clean_text("\n".join(html_parts))
    # 3. Fallback for mock/simple payloads that omit mimeType
    body = payload.get("body", {})
    if body.get("data"):
        decoded = _decode_b64url(body["data"])
        if re.search(r"<(?:!doctype|html|body|div|table|p)\b", decoded, re.I):
            return _html_to_clean_text(decoded)
        return decoded
    for part in payload.get("parts", []) or []:
        nested = _extract_body(part)
        if nested:
            return nested
    return ""


class ReadOnlyGmailClient:
    """Strictly GET-only client for Gmail REST API v1."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: int = 15,
    ) -> None:
        self.base_url = (
            base_url
            or os.environ.get("MAILROOM_GMAIL_BASE_URL")
            or "http://host.openshell.internal:8090"
        ).rstrip("/")
        self.token = token if token is not None else os.environ.get("MAILROOM_GMAIL_TOKEN", "")
        self.timeout = timeout

    def _get_json(self, path: str, query: dict[str, str] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        headers = {"Accept": "application/json", "User-Agent": "PierreMailroom/1.0"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def list_message_ids(self, max_results: int = 25, query_filter: str | None = None) -> list[str]:
        params: dict[str, str] = {"maxResults": str(max_results)}
        if query_filter:
            params["q"] = query_filter
        data = self._get_json("/gmail/v1/users/me/messages", query=params)
        return [item["id"] for item in data.get("messages", [])]

    def get_message(self, msg_id: str) -> MailMessage:
        data = self._get_json(f"/gmail/v1/users/me/messages/{msg_id}")
        payload = data.get("payload", {})
        hdrs = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
        return MailMessage(
            id=data["id"],
            subject=hdrs.get("subject", "(no subject)"),
            sender=hdrs.get("from", "(unknown sender)"),
            date=hdrs.get("date", ""),
            snippet=data.get("snippet", ""),
            body=_extract_body(payload) or data.get("snippet", ""),
            labels=list(data.get("labelIds", [])),
        )

    def fetch_inbox(self, max_results: int = 25, query_filter: str | None = None) -> list[MailMessage]:
        ids = self.list_message_ids(max_results=max_results, query_filter=query_filter)
        return [self.get_message(mid) for mid in ids]
