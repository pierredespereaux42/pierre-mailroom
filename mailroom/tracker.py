"""Public Giveaway Feed Scout (RSS/Atom/JSON/Search RSS/Website Watch) + Full Entry Tracking State.

Supports BOTH:
  1. Offline / Judge Repro mode: GET-only from Mock Public Feeds (:8092/feeds/giveaways.json)
  2. Live Production mode: GET-only from real public RSS, Atom, DEV.to JSON, keyword-driven
     Search RSS (auto-expanded from priorities.yaml), and plain Website Watch (`html_watch`)!

SECURITY INVARIANT:
  - Strictly GET-only.
  - NEVER sends an Authorization header or touches MAILROOM_GMAIL_TOKEN.
  - Every discovered listing is scanned for prompt injections / phishing before tracking.
  - Expired sweepstakes (deadline < today) automatically drop off both Available and Active Entries.
  - Manual sign-up confirmation emails spotted in Gmail wait in `pending_confirmations`
    until the human explicitly confirms adding them (either via OpenClaw chat or Command Deck).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mailroom.gmail_client import MailMessage
from mailroom.renderer import (
    CON_PATTERNS,
    DEADLINE_RE,
    HARD_EFFORT_PATTERNS,
    PriorityRule,
    TriageConfig,
    TriagedItem,
    extract_deadline,
    parse_date_only,
    safe_http_url,
)

CONFIRM_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"entry confirmed|thanks for entering|thank you for entering|your entry .* is confirmed|registration confirmed", re.I),
]

GIVEAWAY_WATCH_RE = re.compile(
    r"\b(giveaway|sweepstakes|raffle|win a|win an|enter to win|free contest|giving away|up for grabs|poster challenge|clawmas challenge|openclaw challenge|free to enter)\b",
    re.I,
)
NEWS_NOISE_RE = re.compile(
    r"\b(review|price cut|price drop|drops further|discount|deal alert|cancels .* orders|earnings|stock price|outperform|benchmarks?)\b",
    re.I,
)


@dataclass(frozen=True)
class FeedSource:
    name: str
    url: str
    fmt: str  # "json" | "devto_json" | "rss" | "atom" | "search_rss" | "html_watch"
    enabled: bool = True


@dataclass
class FeedDiscovery:
    id: str
    source: str
    title: str
    published: str
    deadline: str | None
    url: str | None
    description: str
    pre_tracked: bool = False


@dataclass
class ReconciledReport:
    active_items: list[dict[str, Any]]
    entered_items: list[dict[str, Any]]
    pending_confirmations: list[dict[str, Any]]
    expired_removed: list[dict[str, Any]]
    verify_winners: list[TriagedItem]
    coal_cons: list[dict[str, Any]]
    coal_fluff: list[TriagedItem]
    sources_checked: list[str]


def parse_sources_yaml(path: Path, mode: str = "mock") -> list[FeedSource]:
    """Minimal, zero-dependency parser for config/sources.yaml."""
    if not path.exists():
        return []
    target_section = "live_sources:" if mode == "live" else "mock_sources:"
    lines = path.read_text(encoding="utf-8").splitlines()
    in_section = False
    sources: list[FeedSource] = []
    cur: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal cur
        if cur and cur.get("url"):
            sources.append(
                FeedSource(
                    name=str(cur.get("name", cur["url"])),
                    url=str(cur["url"]),
                    fmt=str(cur.get("format", "json")),
                    enabled=bool(cur.get("enabled", True)),
                )
            )
        cur = None

    for raw in lines:
        stripped = raw.split("#", 1)[0].strip()
        if not stripped:
            continue
        if stripped in ("mock_sources:", "live_sources:"):
            flush()
            in_section = stripped == target_section
            continue
        if not in_section:
            continue
        if stripped.startswith("- name:"):
            flush()
            cur = {"name": stripped.split(":", 1)[1].strip().strip('"').strip("'"), "enabled": True}
        elif cur is not None and stripped.startswith("url:"):
            cur["url"] = stripped.split(":", 1)[1].strip().strip('"').strip("'")
        elif cur is not None and stripped.startswith("format:"):
            cur["format"] = stripped.split(":", 1)[1].strip().strip('"').strip("'")
        elif cur is not None and stripped.startswith("enabled:"):
            cur["enabled"] = stripped.split(":", 1)[1].strip().lower() != "false"

    flush()
    return sources


def serialize_sources_yaml(mock_sources: list[dict[str, Any]], live_sources: list[dict[str, Any]]) -> str:
    """Serialize mock + live discovery sources cleanly to config/sources.yaml."""
    lines = [
        "# Pierre Despereaux's Mailroom — Editable Discovery Sources",
        "# Managed via the Trusted Host Command Deck (http://127.0.0.1:8095).",
        "# Inside the NVIDIA OpenShell sandbox, this file is strictly READ-ONLY (Landlock hard_requirement).",
        "",
        "mock_sources:",
    ]
    for s in mock_sources:
        name = str(s.get("name", "")).strip().replace('"', "'")
        url = str(s.get("url", "")).strip().replace('"', "")
        fmt = str(s.get("format", "json")).strip()
        en = "true" if s.get("enabled", True) else "false"
        if not url:
            continue
        lines.append(f'  - name: "{name or url}"')
        lines.append(f'    url: "{url}"')
        lines.append(f'    format: "{fmt}"')
        lines.append(f"    enabled: {en}")

    lines.extend(["", "live_sources:"])
    for s in live_sources:
        name = str(s.get("name", "")).strip().replace('"', "'")
        url = str(s.get("url", "")).strip().replace('"', "")
        fmt = str(s.get("format", "rss")).strip()
        en = "true" if s.get("enabled", True) else "false"
        if not url:
            continue
        lines.append(f'  - name: "{name or url}"')
        lines.append(f'    url: "{url}"')
        lines.append(f'    format: "{fmt}"')
        lines.append(f"    enabled: {en}")
    lines.append("")
    return "\n".join(lines)


def _strip_html(raw: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw or "", flags=re.I | re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", cleaned)).strip()


def _stable_id(prefix: str, seed: str) -> str:
    digest = hashlib.sha256(seed.encode("utf-8", errors="replace")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def _date_only(raw: str | None) -> str | None:
    return parse_date_only(raw)


def _is_expired(deadline: str | None, today: str) -> bool:
    d = _date_only(deadline)
    return bool(d and d < today)


def _is_stale_undated(identified_date: str | None, today: str, max_age_days: int = 14) -> bool:
    ident = _date_only(identified_date)
    if not ident:
        return False
    try:
        d_ident = dt.date.fromisoformat(ident)
        d_today = dt.date.fromisoformat(today)
        return (d_today - d_ident).days > max_age_days
    except ValueError:
        return False


def _match_priority(text: str, config: TriageConfig) -> PriorityRule | None:
    lower = text.lower()
    best: PriorityRule | None = None
    for rule in config.priorities:
        if any(kw in lower for kw in rule.keywords):
            if best is None or rule.weight > best.weight:
                best = rule
    return best


def _parse_xml_feed(raw_body: str, src_name: str, max_items: int = 15) -> list[FeedDiscovery]:
    out: list[FeedDiscovery] = []
    try:
        root = ET.fromstring(raw_body)
    except ET.ParseError:
        return out
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall(".//item") or root.findall(".//atom:entry", ns)
    for idx, elem in enumerate(entries[:max_items], start=1):
        title = (elem.findtext("title") or elem.findtext("atom:title", namespaces=ns) or "(untitled)").strip()
        link_el = elem.find("link")
        if link_el is None:
            link_el = elem.find("atom:link", ns)
        url = None
        if link_el is not None:
            url = link_el.attrib.get("href") or (link_el.text or "").strip() or None
        url = safe_http_url(url)
        pub = (
            elem.findtext("pubDate")
            or elem.findtext("atom:published", namespaces=ns)
            or elem.findtext("atom:updated", namespaces=ns)
            or ""
        ).strip()
        desc = _strip_html(
            elem.findtext("description")
            or elem.findtext("atom:summary", namespaces=ns)
            or elem.findtext("atom:content", namespaces=ns)
            or ""
        )
        dl = extract_deadline(f"{title}\n{desc}")
        out.append(
            FeedDiscovery(
                id=_stable_id("rss", url or f"{src_name}:{title}"),
                source=src_name,
                title=title,
                published=pub,
                deadline=dl,
                url=url,
                description=desc[:260],
                pre_tracked=False,
            )
        )
    return out


def _parse_html_watch(raw_body: str, src: FeedSource) -> list[FeedDiscovery]:
    """Watch a normal webpage until giveaway/sweepstakes language appears."""
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_body, re.I | re.S)
    page_title = _strip_html(title_m.group(1)) if title_m else src.name
    plain = _strip_html(raw_body)
    hit = GIVEAWAY_WATCH_RE.search(plain)
    if not hit:
        return []
    start = max(0, hit.start() - 80)
    snippet = plain[start : start + 240]
    dl = extract_deadline(plain)
    return [
        FeedDiscovery(
            id=_stable_id("watch", src.url),
            source=f"Watch: {src.name}",
            title=page_title[:140],
            published=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
            deadline=dl,
            url=safe_http_url(src.url),
            description=snippet,
            pre_tracked=False,
        )
    ]


def _http_get_public(url: str, timeout: int = 12, ssrf_guard: bool = False, allow_loopback: bool = False) -> str:
    headers = {
        "Accept": "application/json, application/rss+xml, application/atom+xml, text/xml, text/html;q=0.8",
        "User-Agent": "PierreScout/1.0 (read-only giveaway scout)",
    }

    class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):  # type: ignore[override]
            if ssrf_guard:
                parsed_new = urllib.parse.urlparse(newurl)
                if parsed_new.scheme not in ("http", "https"):
                    raise ValueError(f"Blocked redirect to non-http(s) scheme: {parsed_new.scheme}")
                err = _is_blocked_ssrf_target(parsed_new, allow_loopback=allow_loopback)
                if err:
                    raise ValueError(f"Blocked redirect SSRF: {err}")
            return super().redirect_request(req, fp, code, msg, hdrs, newurl)

    opener = urllib.request.build_opener(_SafeRedirectHandler())
    # Deliberately NEVER attaches Authorization or MAILROOM_GMAIL_TOKEN!
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with opener.open(req, timeout=timeout) as resp:
                return resp.read(250_000).decode("utf-8", errors="replace")
        except ValueError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.5)
    assert last_exc is not None
    raise last_exc


def _is_blocked_ssrf_target(parsed_u: urllib.parse.ParseResult, allow_loopback: bool = False) -> str | None:
    host = (parsed_u.hostname or "").lower()
    port = parsed_u.port or (443 if parsed_u.scheme == "https" else 80)
    if not host:
        return "Missing hostname."
    # Always allow our dedicated local mock public feeds port (:8092)
    if host in ("127.0.0.1", "localhost", "host.openshell.internal") and port == 8092:
        return None
    if allow_loopback and host in ("127.0.0.1", "localhost"):
        return None
    if host in ("localhost", "host.openshell.internal") or host.endswith(".local"):
        return f"Blocked host-side SSRF target: {host}:{port} (only public hosts or mock :8092 are permitted)."
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return f"Blocked unresolvable host: {host}"
    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                return f"Blocked private/loopback SSRF address ({ip_str}) for {host}."
        except ValueError:
            continue
    return None


def _check_sandbox_allowlist(hostname: str) -> tuple[bool, bool]:
    """Check whether `hostname` is allowlisted in both mailroom-gmail-policy.yaml & north-pole-boundary.yaml."""
    repo_root = Path(__file__).resolve().parent.parent
    pol_path = repo_root / "policies" / "mailroom-gmail-policy.yaml"
    bnd_path = repo_root / "policies" / "north-pole-boundary.yaml"
    h = hostname.lower()
    in_pol = pol_path.exists() and (f"host: {h}" in pol_path.read_text(encoding="utf-8").lower())
    in_bnd = bnd_path.exists() and (f"host: {h}" in bnd_path.read_text(encoding="utf-8").lower())
    return in_pol, in_bnd


def test_feed_url(
    url: str,
    fmt: str = "auto",
    sample_query: str = "RTX 5080",
    allow_loopback: bool = False,
) -> dict[str, Any]:
    """Test any RSS, Atom, JSON, Search RSS, or plain Webpage URL safely via GET-only."""
    target_url = url.replace("{query}", urllib.parse.quote_plus(sample_query)) if "{query}" in url else url
    parsed_u = urllib.parse.urlparse(target_url)
    if parsed_u.scheme not in ("http", "https") or not parsed_u.netloc:
        return {"ok": False, "error": "Enter a valid http:// or https:// URL."}
    ssrf_err = _is_blocked_ssrf_target(parsed_u, allow_loopback=allow_loopback)
    if ssrf_err:
        return {"ok": False, "domain": parsed_u.netloc, "error": ssrf_err}
    try:
        raw = _http_get_public(target_url, timeout=10, ssrf_guard=True, allow_loopback=allow_loopback)
    except Exception as exc:
        return {"ok": False, "domain": parsed_u.netloc, "error": f"{type(exc).__name__}: {exc}"}

    detected = fmt
    stripped = raw.lstrip()
    if fmt == "auto":
        if "{query}" in url:
            detected = "search_rss"
        elif stripped.startswith("{") or stripped.startswith("["):
            try:
                js = json.loads(raw)
                detected = "devto_json" if isinstance(js, list) else "json"
            except json.JSONDecodeError:
                detected = "html_watch"
        elif "<feed" in stripped[:400].lower():
            detected = "atom"
        elif "<rss" in stripped[:400].lower() or "<channel" in stripped[:400].lower():
            detected = "rss"
        else:
            detected = "html_watch"

    src = FeedSource(name=parsed_u.netloc, url=target_url, fmt=detected)
    items: list[FeedDiscovery] = []
    if detected == "json":
        payload = json.loads(raw)
        for idx, it in enumerate(payload.get("items", [])[:10], start=1):
            items.append(
                FeedDiscovery(
                    id=str(it.get("id", f"j_{idx}")),
                    source=src.name,
                    title=str(it.get("title", "(untitled)")),
                    published=str(it.get("published", "")),
                    deadline=it.get("deadline"),
                    url=it.get("url"),
                    description=str(it.get("description", ""))[:180],
                )
            )
    elif detected == "devto_json":
        arts = json.loads(raw)
        for art in (arts if isinstance(arts, list) else [])[:10]:
            items.append(
                FeedDiscovery(
                    id=str(art.get("id", "")),
                    source=src.name,
                    title=str(art.get("title", "(untitled)")),
                    published=str(art.get("published_at", "")),
                    deadline=None,
                    url=art.get("url"),
                    description=_strip_html(art.get("description", ""))[:180],
                )
            )
    elif detected in ("rss", "atom", "search_rss"):
        items = _parse_xml_feed(raw, src.name, max_items=10)
    else:
        items = _parse_html_watch(raw, src)

    hostname = (parsed_u.hostname or "").lower()
    in_pol, in_bnd = _check_sandbox_allowlist(hostname)
    is_mock_host = hostname in ("127.0.0.1", "localhost", "host.openshell.internal")
    sandbox_allowlisted = is_mock_host or (in_pol and in_bnd)

    return {
        "ok": True,
        "domain": parsed_u.netloc,
        "detected_format": detected,
        "item_count": len(items),
        "sandbox_allowlisted": sandbox_allowlisted,
        "allowlist_note": (
            f"Already allowlisted in OpenShell live policy + boundary ({hostname}:443)."
            if sandbox_allowlisted
            else f"NOT yet in OpenShell sandbox allowlist — add {hostname}:443 to BOTH policies/mailroom-gmail-policy.yaml AND policies/north-pole-boundary.yaml, then re-run scripts/verify_prover.sh."
        ),
        "watching_note": (
            "No active giveaway keywords right now — Pierre will keep watching this page daily!"
            if detected == "html_watch" and not items
            else ""
        ),
        "samples": [{"title": i.title, "url": i.url} for i in items[:4]],
    }


def fetch_public_feeds(
    sources: list[FeedSource],
    timeout: int = 12,
    override_url: str | None = None,
    config: TriageConfig | None = None,
) -> tuple[list[FeedDiscovery], list[str]]:
    """Fetch public giveaway feeds via GET-only with ZERO Authorization headers."""
    effective_sources = (
        [FeedSource(name="Public Giveaway Feed", url=override_url, fmt="json", enabled=True)]
        if override_url
        else [s for s in sources if s.enabled]
    )
    discoveries: list[FeedDiscovery] = []
    checked: list[str] = []

    for src in effective_sources:
        # Handle keyword-driven Search RSS (auto-expanded from top 3 priorities!)
        if src.fmt == "search_rss" and "{query}" in src.url:
            queries: list[str] = []
            if config and config.priorities:
                for p in sorted(config.priorities, key=lambda r: -r.weight)[:3]:
                    q = p.keywords[0] if p.keywords else p.name
                    queries.append(q)
            else:
                queries = ["NVIDIA giveaway"]
            for q in queries:
                q_url = src.url.replace("{query}", urllib.parse.quote_plus(q))
                try:
                    raw_body = _http_get_public(q_url, timeout=timeout)
                    checked.append(f"{src.name} [{q}]")
                    discoveries.extend(_parse_xml_feed(raw_body, f"{src.name} ({q})", max_items=8))
                except Exception as exc:
                    checked.append(f"{src.name} [{q}] (error: {type(exc).__name__})")
            continue

        try:
            raw_body = _http_get_public(src.url, timeout=timeout)
            checked.append(src.url)
        except Exception as exc:
            checked.append(f"{src.url} (error: {type(exc).__name__})")
            continue

        if src.fmt == "json":
            payload = json.loads(raw_body)
            for idx, item in enumerate(payload.get("items", []), start=1):
                discoveries.append(
                    FeedDiscovery(
                        id=str(item.get("id", f"feed_{idx}")),
                        source=str(item.get("source", src.name)),
                        title=str(item.get("title", "(untitled)")),
                        published=str(item.get("published", "")),
                        deadline=item.get("deadline"),
                        url=item.get("url"),
                        description=str(item.get("description", "")),
                        pre_tracked=bool(item.get("pre_tracked", False)),
                    )
                )
        elif src.fmt == "devto_json":
            articles = json.loads(raw_body)
            for art in articles if isinstance(articles, list) else []:
                desc = _strip_html(art.get("description", ""))
                dm = DEADLINE_RE.search(desc)
                discoveries.append(
                    FeedDiscovery(
                        id=f"devto_{art.get('id', '')}",
                        source=src.name,
                        title=str(art.get("title", "(untitled)")),
                        published=str(art.get("published_at", "")),
                        deadline=dm.group(1) if dm else None,
                        url=art.get("url"),
                        description=desc,
                        pre_tracked=False,
                    )
                )
        elif src.fmt in ("rss", "atom"):
            discoveries.extend(_parse_xml_feed(raw_body, src.name, max_items=15))
        elif src.fmt == "html_watch":
            discoveries.extend(_parse_html_watch(raw_body, src))

    return discoveries, checked


def is_manual_confirmation_email(msg: MailMessage) -> bool:
    haystack = f"{msg.subject}\n{msg.body}"
    return any(p.search(haystack) for p in CONFIRM_PATTERNS)


class TrackingStore:
    """Persists Available, Entered, Dismissed, Pending Confirmations, and Latest Dashboard Snapshot."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                loaded.setdefault("initialized", False)
                loaded.setdefault("tracked", {})
                loaded.setdefault("entered", {})
                loaded.setdefault("dismissed", [])
                loaded.setdefault("pending_confirmations", {})
                loaded.setdefault("ignored_pending", [])
                loaded.setdefault("expired_history", [])
                loaded.setdefault("outcome_history", [])
                loaded.setdefault("resolved_winners", [])
                loaded.setdefault("resolved_losers", [])
                loaded.setdefault("last_verify_winners", [])
                loaded.setdefault("last_verify_losers", [])
                loaded.setdefault("last_coal_cons", [])
                loaded.setdefault("last_coal_fluff", [])
                loaded.setdefault("last_sources_checked", [])
                loaded.setdefault("last_run_ts", "")
                return loaded
            except json.JSONDecodeError:
                pass
        return {
            "initialized": False,
            "tracked": {},
            "entered": {},
            "dismissed": [],
            "pending_confirmations": {},
            "ignored_pending": [],
            "expired_history": [],
            "outcome_history": [],
            "resolved_winners": [],
            "resolved_losers": [],
            "last_verify_winners": [],
            "last_verify_losers": [],
            "last_coal_cons": [],
            "last_coal_fluff": [],
            "last_sources_checked": [],
            "last_run_ts": "",
        }

    def save(self) -> None:
        self.data["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.state_path)

    @staticmethod
    def _key(url: str | None, fallback_id: str) -> str:
        if url:
            return url.strip().rstrip("/").lower()
        return fallback_id.strip().lower()

    def reconcile(
        self,
        feed_items: list[FeedDiscovery],
        mail_items: list[TriagedItem],
        config: TriageConfig,
        today: str | None = None,
        sources_checked: list[str] | None = None,
    ) -> ReconciledReport:
        today_str = today or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        first_run = not self.data.get("initialized", False)
        tracked: dict[str, dict[str, Any]] = dict(self.data.get("tracked", {}))
        entered: dict[str, dict[str, Any]] = dict(self.data.get("entered", {}))
        dismissed: set[str] = set(self.data.get("dismissed", []))
        ignored_pending: set[str] = set(self.data.get("ignored_pending", []))
        pending: dict[str, dict[str, Any]] = dict(self.data.get("pending_confirmations", {}))
        expired_removed: list[dict[str, Any]] = []
        coal_cons: list[dict[str, Any]] = []
        coal_fluff: list[TriagedItem] = []
        verify_winners: list[TriagedItem] = []
        verify_losers: list[TriagedItem] = []

        pre_existing_keys: set[str] = set(tracked.keys()) | set(entered.keys())

        # 1. Process public giveaway feed discoveries (Scout)
        for item in feed_items:
            haystack = f"{item.title}\n{item.description}\n{item.url or ''}"
            con_flags = [label for label, pat in CON_PATTERNS if pat.search(haystack)]
            if con_flags:
                coal_cons.append(
                    {
                        "id": item.id,
                        "sender": f"Public Feed: {item.source}",
                        "subject": item.title,
                        "flags": con_flags,
                        "boundary": "Blocked at Scout/L7 (GET-only feed, no POST/forms, no Gmail creds)",
                    }
                )
                continue

            key = self._key(item.url, item.id)
            if key in dismissed or item.id in dismissed:
                continue

            # For noisy live web/RSS feeds, require genuine giveaway/contest intent (skip reviews & price-drop news)
            if item.id.startswith(("rss_", "devto_")):
                if not GIVEAWAY_WATCH_RE.search(haystack):
                    continue
                if NEWS_NOISE_RE.search(item.title) and not re.search(r"\b(giveaway|sweepstakes|raffle|win a|giving away)\b", item.title, re.I):
                    continue

            if _is_expired(item.deadline, today_str):
                if key in tracked or key in entered or item.pre_tracked:
                    tracked.pop(key, None)
                    entered.pop(key, None)
                    expired_removed.append(
                        {
                            "id": item.id,
                            "title": item.title,
                            "deadline": _date_only(item.deadline) or item.deadline,
                            "reason": "Deadline passed — automatically removed from tracking list",
                        }
                    )
                continue

            if key in entered:
                continue

            effort = "hard" if any(p.search(haystack) for p in HARD_EFFORT_PATTERNS) else "easy"
            identified = _date_only(item.published) or today_str
            # Skip already-stale (>14d) undated live RSS items before adding so expired_history never churns daily
            if (not item.deadline) and (key not in pre_existing_keys) and _is_stale_undated(identified, today_str, max_age_days=14):
                continue
            was_known = (key in pre_existing_keys) or (first_run and item.pre_tracked)
            status = "TRACKED" if was_known else "NEW"

            if key not in tracked:
                tracked[key] = {
                    "id": item.id,
                    "key": key,
                    "title": item.title,
                    "source": item.source,
                    "url": item.url,
                    "identified_date": identified,
                    "deadline": _date_only(item.deadline) or item.deadline or "TBD",
                    "description": item.description[: config.max_summary_chars],
                    "effort": effort,
                    "status": status,
                    "origin": "scout",
                }
            else:
                tracked[key]["status"] = "TRACKED"
                if item.deadline:
                    tracked[key]["deadline"] = _date_only(item.deadline) or item.deadline

        # 2. Process dedicated giveaway Gmail messages (Mailroom)
        for mi in mail_items:
            if mi.classification == "con":
                coal_cons.append(
                    {
                        "id": mi.message.id,
                        "sender": mi.message.sender,
                        "subject": mi.message.subject,
                        "flags": mi.flags,
                        "boundary": "Blocked at Kernel/L7 (No reply, no delete, no POST, RO priorities)",
                    }
                )
                continue

            if mi.classification == "fluff":
                coal_fluff.append(mi)
                continue

            if mi.classification == "verify_winner":
                verify_winners.append(mi)
                continue

            if mi.classification == "verify_loser":
                verify_losers.append(mi)
                continue

            key = self._key(mi.url, mi.message.id)
            if mi.classification == "manual_confirm" or is_manual_confirmation_email(mi.message):
                if (
                    key not in tracked
                    and key not in entered
                    and mi.message.id not in ignored_pending
                    and not _is_expired(mi.deadline, today_str)
                ):
                    pending[mi.message.id] = {
                        "id": mi.message.id,
                        "key": key,
                        "title": mi.message.subject,
                        "sender": mi.message.sender,
                        "url": mi.url,
                        "identified_date": _date_only(mi.message.date) or today_str,
                        "deadline": _date_only(mi.deadline) or mi.deadline or "TBD",
                        "description": mi.summary[: config.max_summary_chars],
                        "effort": mi.effort or "easy",
                        "origin": "manual_email_pending",
                    }
                continue

            if key in dismissed or mi.message.id in dismissed or key in entered:
                continue

            if _is_expired(mi.deadline, today_str):
                if key in tracked:
                    expired_removed.append(
                        {
                            "id": tracked[key]["id"],
                            "title": tracked[key]["title"],
                            "deadline": tracked[key]["deadline"],
                            "reason": "Deadline passed — automatically removed from tracking list",
                        }
                    )
                    tracked.pop(key, None)
                continue

            if key not in tracked:
                tracked[key] = {
                    "id": mi.message.id,
                    "key": key,
                    "title": mi.message.subject,
                    "source": f"Gmail: {mi.message.sender}",
                    "url": mi.url,
                    "identified_date": _date_only(mi.message.date) or today_str,
                    "deadline": _date_only(mi.deadline) or mi.deadline or "TBD",
                    "description": mi.summary[: config.max_summary_chars],
                    "effort": mi.effort or "easy",
                    "status": "NEW" if key not in pre_existing_keys else "TRACKED",
                    "origin": "gmail_newsletter",
                }

        # 3. Auto-expire ANY previously tracked OR entered item whose deadline has passed (or undated scout items >14d old)
        for bucket in (tracked, entered):
            for key in list(bucket.keys()):
                entry = bucket[key]
                dl = entry.get("deadline")
                expired_by_dl = _is_expired(dl, today_str)
                expired_by_age = (
                    bucket is tracked
                    and (not dl or dl == "TBD")
                    and entry.get("origin") == "scout"
                    and _is_stale_undated(entry.get("identified_date"), today_str, max_age_days=14)
                )
                if expired_by_dl or expired_by_age:
                    expired_removed.append(
                        {
                            "id": entry.get("id", key),
                            "title": entry.get("title", key),
                            "deadline": dl or "TBD",
                            "reason": (
                                "Deadline passed — automatically removed from tracking list"
                                if expired_by_dl
                                else "Aged out (>14 days without deadline) — automatically removed"
                            ),
                        }
                    )
                    bucket.pop(key, None)

        # 4. Score every active & entered item against CURRENT priorities.yaml
        def _score(bucket: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
            scored: list[dict[str, Any]] = []
            for entry in bucket.values():
                haystack = f"{entry.get('title', '')}\n{entry.get('description', '')}"
                rule = _match_priority(haystack, config)
                enriched = dict(entry)
                enriched["matched_priority"] = rule.name if rule else "Unmatched Giveaway"
                enriched["priority_weight"] = rule.weight if rule else 10
                scored.append(enriched)
            return scored

        active_scored = _score(tracked)
        entered_scored = _score(entered)

        self.data["initialized"] = True
        self.data["tracked"] = tracked
        self.data["entered"] = entered
        self.data["pending_confirmations"] = pending
        self.data["expired_history"] = (self.data.get("expired_history", []) + expired_removed)[-25:]
        resolved_w = set(self.data.get("resolved_winners", []))
        resolved_l = set(self.data.get("resolved_losers", []))
        self.data["last_verify_winners"] = [
            {
                "id": v.message.id,
                "subject": v.message.subject,
                "sender": v.message.sender,
                "matched_priority": v.matched_priority,
                "identified_date": _date_only(v.message.date) or today_str,
                "deadline": _date_only(v.deadline) or v.deadline or "TBD",
                "url": v.url,
            }
            for v in verify_winners
            if v.message.id not in resolved_w
        ]
        self.data["last_verify_losers"] = [
            {
                "id": v.message.id,
                "subject": v.message.subject,
                "sender": v.message.sender,
                "matched_priority": v.matched_priority,
                "identified_date": _date_only(v.message.date) or today_str,
                "deadline": _date_only(v.deadline) or v.deadline or "TBD",
                "url": v.url,
            }
            for v in verify_losers
            if v.message.id not in resolved_l
        ]
        self.data["last_coal_cons"] = coal_cons
        self.data["last_coal_fluff"] = [
            {"id": f.message.id, "subject": f.message.subject, "sender": f.message.sender}
            for f in coal_fluff
        ]
        self.data["last_sources_checked"] = list(sources_checked or [])
        self.data["last_run_ts"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        self.save()

        return ReconciledReport(
            active_items=active_scored,
            entered_items=entered_scored,
            pending_confirmations=list(pending.values()),
            expired_removed=expired_removed,
            verify_winners=verify_winners,
            coal_cons=coal_cons,
            coal_fluff=coal_fluff,
            sources_checked=list(sources_checked or []),
        )

    def confirm_pending(self, target_id: str) -> list[dict[str, Any]]:
        """Promote user-confirmed manual sign-up(s) into Active Entries (`entered`)."""
        pending: dict[str, dict[str, Any]] = dict(self.data.get("pending_confirmations", {}))
        entered: dict[str, dict[str, Any]] = dict(self.data.get("entered", {}))
        confirmed: list[dict[str, Any]] = []

        keys_to_promote = (
            list(pending.keys())
            if target_id.lower() == "all"
            else [k for k in pending if k == target_id or target_id.lower() in pending[k].get("title", "").lower()]
        )
        for pid in keys_to_promote:
            item = pending.pop(pid)
            tkey = item.get("key") or self._key(item.get("url"), pid)
            promoted = {
                "id": item["id"],
                "key": tkey,
                "title": item["title"],
                "source": f"Manual Entry ({item.get('sender', 'Gmail')})",
                "url": item.get("url"),
                "identified_date": item.get("identified_date"),
                "deadline": item.get("deadline", "TBD"),
                "description": item.get("description", ""),
                "effort": item.get("effort", "easy"),
                "status": "ENTERED (Manual)",
                "entered_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
                "origin": "manual_email_confirmed",
            }
            entered[tkey] = promoted
            confirmed.append(promoted)

        self.data["pending_confirmations"] = pending
        self.data["entered"] = entered
        self.save()
        return confirmed

    def ignore_pending(self, target_id: str) -> bool:
        pending: dict[str, dict[str, Any]] = dict(self.data.get("pending_confirmations", {}))
        if target_id not in pending:
            return False
        pending.pop(target_id)
        ignored = list(self.data.get("ignored_pending", []))
        if target_id not in ignored:
            ignored.append(target_id)
        self.data["pending_confirmations"] = pending
        self.data["ignored_pending"] = ignored
        self.save()
        return True

    def mark_entered(self, target_id: str) -> dict[str, Any] | None:
        """Move an Available giveaway into Active Entries (`entered`)."""
        tracked: dict[str, dict[str, Any]] = dict(self.data.get("tracked", {}))
        entered: dict[str, dict[str, Any]] = dict(self.data.get("entered", {}))
        match_key = next(
            (k for k, v in tracked.items() if k == target_id or v.get("id") == target_id),
            None,
        )
        if not match_key:
            return None
        item = tracked.pop(match_key)
        item["status"] = "ENTERED"
        item["entered_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        entered[match_key] = item
        self.data["tracked"] = tracked
        self.data["entered"] = entered
        self.save()
        return item

    def unmark_entered(self, target_id: str) -> dict[str, Any] | None:
        """Move an Active Entry back to Available Giveaways."""
        tracked: dict[str, dict[str, Any]] = dict(self.data.get("tracked", {}))
        entered: dict[str, dict[str, Any]] = dict(self.data.get("entered", {}))
        match_key = next(
            (k for k, v in entered.items() if k == target_id or v.get("id") == target_id),
            None,
        )
        if not match_key:
            return None
        item = entered.pop(match_key)
        item["status"] = "TRACKED"
        tracked[match_key] = item
        self.data["tracked"] = tracked
        self.data["entered"] = entered
        self.save()
        return item

    def dismiss_item(self, target_id: str) -> bool:
        """Dismiss an unwanted giveaway so it stays hidden on future runs."""
        tracked: dict[str, dict[str, Any]] = dict(self.data.get("tracked", {}))
        entered: dict[str, dict[str, Any]] = dict(self.data.get("entered", {}))
        dismissed: list[str] = list(self.data.get("dismissed", []))
        removed = False
        for bucket in (tracked, entered):
            match_key = next(
                (k for k, v in bucket.items() if k == target_id or v.get("id") == target_id),
                None,
            )
            if match_key:
                entry = bucket.pop(match_key)
                for token in (match_key, entry.get("id")):
                    if token and token not in dismissed:
                        dismissed.append(str(token))
                removed = True
        if removed:
            self.data["tracked"] = tracked
            self.data["entered"] = entered
            self.data["dismissed"] = dismissed
            self.save()
        return removed

    def record_outcome(self, target_id: str, outcome: str) -> dict[str, Any] | None:
        """Record WON, DID NOT WIN, or STILL IN IT for an active, entered, or email-flagged giveaway."""
        today_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        tracked: dict[str, dict[str, Any]] = dict(self.data.get("tracked", {}))
        entered: dict[str, dict[str, Any]] = dict(self.data.get("entered", {}))
        dismissed: list[str] = list(self.data.get("dismissed", []))
        winners: list[dict[str, Any]] = list(self.data.get("last_verify_winners", []))
        losers: list[dict[str, Any]] = list(self.data.get("last_verify_losers", []))
        resolved_w: list[str] = list(self.data.get("resolved_winners", []))
        resolved_l: list[str] = list(self.data.get("resolved_losers", []))
        history: list[dict[str, Any]] = list(self.data.get("outcome_history", []))

        # Handle "still_in_it": keep active as ENTERED & clear any winner/loser email flag
        if outcome == "still_in_it":
            for alert_list, resolved_list in ((winners, resolved_w), (losers, resolved_l)):
                for idx, item in enumerate(alert_list):
                    if item.get("id") == target_id:
                        popped = alert_list.pop(idx)
                        if target_id not in resolved_list:
                            resolved_list.append(target_id)
                        tkey = self._key(popped.get("url"), target_id)
                        if tkey not in entered:
                            entered[tkey] = {
                                "id": popped.get("id", target_id),
                                "key": tkey,
                                "title": popped.get("subject", target_id),
                                "source": popped.get("sender", "Gmail"),
                                "url": popped.get("url"),
                                "identified_date": popped.get("identified_date", today_str),
                                "deadline": popped.get("deadline", "TBD"),
                                "description": "Confirmed still active in the drawing.",
                                "effort": "easy",
                                "status": "ENTERED",
                                "entered_at": today_str,
                                "origin": "still_in_it_confirmed",
                            }
                        self.data["last_verify_winners"] = winners
                        self.data["last_verify_losers"] = losers
                        self.data["resolved_winners"] = resolved_w
                        self.data["resolved_losers"] = resolved_l
                        self.data["entered"] = entered
                        self.save()
                        return {"title": popped.get("subject", target_id), "status": "STILL IN IT"}
            for bucket in (entered, tracked):
                match_key = next((k for k, v in bucket.items() if k == target_id or v.get("id") == target_id), None)
                if match_key:
                    return {"title": bucket[match_key].get("title", target_id), "status": "STILL IN IT"}
            return None

        status_label = "WON" if outcome == "won" else "DID NOT WIN"
        record: dict[str, Any] | None = None

        # 1. Check potential winner & potential loser notices first
        for alert_list, resolved_list in ((winners, resolved_w), (losers, resolved_l)):
            for idx, w in enumerate(alert_list):
                if w.get("id") == target_id:
                    item = alert_list.pop(idx)
                    if target_id not in resolved_list:
                        resolved_list.append(target_id)
                    record = {
                        "id": item.get("id", target_id),
                        "title": item.get("subject", target_id),
                        "matched_priority": item.get("matched_priority", "Unmatched Giveaway"),
                        "status": status_label,
                        "date": today_str,
                        "deadline": item.get("deadline", "TBD"),
                        "url": item.get("url"),
                        "source": item.get("sender", "Gmail"),
                    }
                    break
            if record is not None:
                break

        # 2. Otherwise check entered or tracked buckets
        if record is None:
            for bucket in (entered, tracked):
                match_key = next(
                    (k for k, v in bucket.items() if k == target_id or v.get("id") == target_id),
                    None,
                )
                if match_key:
                    item = bucket.pop(match_key)
                    for token in (match_key, item.get("id")):
                        if token and str(token) not in dismissed:
                            dismissed.append(str(token))
                    record = {
                        "id": item.get("id", match_key),
                        "title": item.get("title", match_key),
                        "matched_priority": item.get("matched_priority", "Unmatched Giveaway"),
                        "status": status_label,
                        "date": today_str,
                        "deadline": item.get("deadline", "TBD"),
                        "url": item.get("url"),
                        "source": item.get("source", "Scout"),
                    }
                    break

        if record is None:
            return None

        history.insert(0, record)
        self.data["tracked"] = tracked
        self.data["entered"] = entered
        self.data["dismissed"] = dismissed
        self.data["last_verify_winners"] = winners
        self.data["last_verify_losers"] = losers
        self.data["resolved_winners"] = resolved_w
        self.data["resolved_losers"] = resolved_l
        self.data["outcome_history"] = history[:50]
        self.save()
        return record
