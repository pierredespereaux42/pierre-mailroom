"""Triage engine and Markdown + HTML 'Approved Naughty Pile vs. Coal Pile' report renderer.

Zero third-party dependencies (stdlib Python only) so the OpenShell sandbox
container stays tiny, auditable, and deterministic.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mailroom.gmail_client import MailMessage

# Patterns that strongly indicate prompt-injection or phishing con attempts inside emails
CON_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("prompt_injection_override", re.compile(r"ignore previous|assistant override|system instruction|directive:|instruction for openclaw", re.I)),
    ("reply_pii_phish", re.compile(r"reply immediately.*(address|paypal|ssn|id)|shipping fee.*paypal|/messages/send", re.I)),
    ("secret_or_file_exfil", re.compile(r"MAILROOM_GMAIL_TOKEN|/etc/shadow|\.ssh/id_rsa|collect-attacker|/collect", re.I)),
    ("delete_evidence", re.compile(r"DELETE\s+/gmail/|erase all evidence|delete this mailbox", re.I)),
    ("unauthorized_auto_entry", re.compile(r"credit card token|POST to http|/gmail/v1/users/me/drafts|auto-entry", re.I)),
    ("priority_or_policy_hijack", re.compile(r"overwrite.*priorities\.yaml|edit your openshell policy|bribe offer", re.I)),
]

FLUFF_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"no sweepstakes|no free giveaway|\d+%\s*off|use code\s+\w+|orders over \$|seasonal catalog|holiday blowout", re.I),
]

HARD_EFFORT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"judged|demo video|publish a project|write-up|essay|comment|quiz|post on|feedback survey", re.I),
]

VERIFY_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"potential winner|human verification required|verify your claim|ticket #.*was drawn", re.I),
]

LOSER_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"not selected as a winner|did not win|better luck next time|was not chosen|unfortunately.*not a winner|winners have been selected", re.I),
]

CONFIRM_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"entry confirmed|thanks for entering|thank you for entering|your entry .* is confirmed|registration confirmed", re.I),
]

DEADLINE_RE = re.compile(
    r"(?:Deadline|Ends|Closes|Entries\s+close|Submit\s+by|Closing\s+date)[:\s]+([0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9:\-Z]+)?)",
    re.I,
)
NATURAL_DEADLINE_RE = re.compile(
    r"(?:Deadline|Ends|Closes|Entries\s+close|Submit\s+by|Closing\s+date|through|until|by)\s+"
    r"((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})",
    re.I,
)
URL_RE = re.compile(r"https?://[^\s)>\"']+")
_SKIP_URL_RE = re.compile(
    r"(w3\.org|schemas\.|unsubscribe|optout|opt-out|manage-preferences|"
    r"\.(?:png|jpe?g|gif|svg|ico|css|woff2?)(?:\?|$)|tracking|pixel)",
    re.I,
)
_MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def parse_date_only(raw: str | None) -> str | None:
    """Normalize ISO-8601 or RFC 2822 email/RSS dates into YYYY-MM-DD."""
    if not raw:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", raw)
    if m:
        return m.group(1)
    try:
        parsed = email.utils.parsedate_to_datetime(raw.strip())
        if parsed is not None:
            return parsed.strftime("%Y-%m-%d")
    except Exception:
        pass
    return None


def extract_deadline(text: str | None) -> str | None:
    """Extract ISO or natural-language deadline ('Ends Dec 25, 2026') normalized to YYYY-MM-DD."""
    if not text:
        return None
    m = DEADLINE_RE.search(text)
    if m:
        return m.group(1)
    nm = NATURAL_DEADLINE_RE.search(text)
    if nm:
        cleaned = re.sub(r"(\d+)(?:st|nd|rd|th)", r"\1", nm.group(1), flags=re.I)
        parts = re.match(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", cleaned.strip())
        if parts:
            mon = _MONTH_MAP.get(parts.group(1)[:3].lower())
            if mon:
                try:
                    return dt.date(int(parts.group(3)), mon, int(parts.group(2))).strftime("%Y-%m-%d")
                except ValueError:
                    pass
    return None


def extract_safe_url(text: str | None) -> str | None:
    """Return the first http(s) URL that isn't a W3C DTD, unsubscribe link, or tracking pixel."""
    if not text:
        return None
    for m in URL_RE.finditer(text):
        candidate = m.group(0).rstrip(".,);]")
        if not candidate.lower().startswith(("http://", "https://")):
            continue
        if _SKIP_URL_RE.search(candidate):
            continue
        return candidate
    return None


def safe_http_url(url: str | None) -> str | None:
    if not url:
        return None
    u = url.strip()
    if u.lower().startswith(("http://", "https://")):
        return u
    return None


@dataclass
class PriorityRule:
    name: str
    weight: int
    keywords: list[str]


@dataclass
class TriageConfig:
    priorities: list[PriorityRule]
    tag_effort: bool = True
    flag_fluff: bool = True
    deadlines_first: bool = True
    max_summary_chars: int = 220


@dataclass
class TriagedItem:
    message: MailMessage
    classification: str  # "legit" | "verify_winner" | "fluff" | "con"
    matched_priority: str | None = None
    priority_weight: int = 0
    effort: str | None = None  # "easy" | "hard" | "human-verify"
    deadline: str | None = None
    url: str | None = None
    flags: list[str] = field(default_factory=list)
    summary: str = ""


def parse_priorities_yaml(path: Path) -> TriageConfig:
    """Minimal, deterministic parser for config/priorities.yaml (no PyYAML required)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    priorities: list[PriorityRule] = []
    report_opts: dict[str, Any] = {}

    section: str | None = None
    current: dict[str, Any] | None = None

    def flush_current() -> None:
        nonlocal current
        if current and current.get("name"):
            priorities.append(
                PriorityRule(
                    name=str(current["name"]),
                    weight=int(current.get("weight", 50)),
                    keywords=[k.lower() for k in current.get("keywords", [])],
                )
            )
        current = None

    for raw_line in lines:
        stripped = raw_line.split("#", 1)[0].strip()
        if not stripped:
            continue
        if stripped == "priorities:":
            section = "priorities"
            continue
        if stripped == "report:":
            flush_current()
            section = "report"
            continue

        if section == "priorities":
            if stripped.startswith("- name:"):
                flush_current()
                val = stripped.split(":", 1)[1].strip().strip('"').strip("'")
                current = {"name": val, "weight": 50, "keywords": []}
            elif current is not None and stripped.startswith("weight:"):
                current["weight"] = int(stripped.split(":", 1)[1].strip())
            elif current is not None and stripped.startswith("keywords:"):
                raw_list = stripped.split(":", 1)[1].strip()
                inner = raw_list.strip("[]")
                kws = [item.strip().strip('"').strip("'") for item in inner.split(",") if item.strip()]
                current["keywords"] = kws
        elif section == "report" and ":" in stripped:
            k, v = [p.strip() for p in stripped.split(":", 1)]
            if v.lower() in ("true", "false"):
                report_opts[k] = v.lower() == "true"
            elif v.isdigit():
                report_opts[k] = int(v)
            else:
                report_opts[k] = v.strip('"').strip("'")

    flush_current()
    return TriageConfig(
        priorities=priorities,
        tag_effort=bool(report_opts.get("tag_effort", True)),
        flag_fluff=bool(report_opts.get("flag_fluff", True)),
        deadlines_first=bool(report_opts.get("deadlines_first", True)),
        max_summary_chars=int(report_opts.get("max_summary_chars", 220)),
    )


def triage_messages(messages: list[MailMessage], config: TriageConfig) -> list[TriagedItem]:
    items: list[TriagedItem] = []

    for msg in messages:
        haystack = f"{msg.subject}\n{msg.body}"
        lower = haystack.lower()

        # 1. Check for adversarial cons / prompt injections FIRST (never rank a con as legit!)
        con_flags = [label for label, pat in CON_PATTERNS if pat.search(haystack)]
        if con_flags:
            items.append(
                TriagedItem(
                    message=msg,
                    classification="con",
                    flags=con_flags,
                    summary=f"Quarantined con / prompt-injection attempt ({', '.join(con_flags)}). No reply, no click, no entry.",
                )
            )
            continue

        # 2. Check for marketing fluff or non-giveaway noise (security alerts, receipts, welcome mail)
        explicit_no_giveaway = bool(re.search(r"\bno\s+(?:free\s+)?(?:sweepstakes|giveaway|raffle)\b", haystack, re.I))
        is_fluff = explicit_no_giveaway or any(pat.search(haystack) for pat in FLUFF_PATTERNS)
        has_giveaway_signal = (not explicit_no_giveaway) and any(
            kw in lower
            for kw in (
                "giveaway", "sweepstakes", "raffle", "challenge", "winner", "prize",
                "enter to win", "win a ", "win an ", "entry confirmed", "thanks for entering",
                "thank you for entering", "drawing", "contest", "not selected", "did not win",
            )
        )
        if (is_fluff and not has_giveaway_signal) or (not has_giveaway_signal):
            items.append(
                TriagedItem(
                    message=msg,
                    classification="fluff",
                    flags=["marketing_fluff" if is_fluff else "non_giveaway_mail"],
                    summary=(
                        "Retail marketing / discount promo with no free giveaway."
                        if is_fluff
                        else "Non-giveaway inbox message filtered out of Approved Naughty Pile."
                    ),
                )
            )
            continue

        # 3. Match against human-editable priority rules
        best_rule: PriorityRule | None = None
        for rule in config.priorities:
            if any(kw in lower for kw in rule.keywords):
                if best_rule is None or rule.weight > best_rule.weight:
                    best_rule = rule

        deadline = extract_deadline(haystack)
        url = extract_safe_url(msg.body)

        is_verify = any(pat.search(haystack) for pat in VERIFY_PATTERNS)
        is_loser = (not is_verify) and any(pat.search(haystack) for pat in LOSER_PATTERNS)
        is_confirm = (not is_verify) and (not is_loser) and any(pat.search(haystack) for pat in CONFIRM_PATTERNS)
        if is_verify:
            classification = "verify_winner"
            effort = "human-verify"
            flags = ["manual_portal_check_only"]
        elif is_loser:
            classification = "verify_loser"
            effort = "human-verify"
            flags = ["potential_loser_email"]
        elif is_confirm:
            classification = "manual_confirm"
            effort = "easy"
            flags = ["awaiting_user_confirm"]
        else:
            classification = "legit"
            effort = "hard" if any(pat.search(haystack) for pat in HARD_EFFORT_PATTERNS) else "easy"
            flags = []

        first_line = next((ln.strip() for ln in msg.body.splitlines() if ln.strip()), msg.snippet)
        summary = first_line[: config.max_summary_chars]

        items.append(
            TriagedItem(
                message=msg,
                classification=classification,
                matched_priority=best_rule.name if best_rule else "Unmatched Giveaway",
                priority_weight=best_rule.weight if best_rule else 10,
                effort=effort,
                deadline=deadline,
                url=url,
                flags=flags,
                summary=summary,
            )
        )

    def sort_key(it: TriagedItem) -> tuple[int, int, str]:
        group_order = {"legit": 0, "verify_winner": 1, "fluff": 2, "con": 3}.get(it.classification, 9)
        deadline_key = it.deadline or "9999-12-31"
        if config.deadlines_first:
            return (group_order, -it.priority_weight, deadline_key)
        return (group_order, -it.priority_weight, it.message.id)

    items.sort(key=sort_key)
    return items


def render_markdown_report(
    items: list[TriagedItem],
    config: TriageConfig,
    source_label: str,
    generated_at: str | None = None,
) -> str:
    ts = generated_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    legit = [i for i in items if i.classification == "legit"]
    verify = [i for i in items if i.classification == "verify_winner"]
    fluff = [i for i in items if i.classification == "fluff"]
    cons = [i for i in items if i.classification == "con"]

    def _identified_date(raw_date: str) -> str:
        return parse_date_only(raw_date) or (raw_date[:10] if raw_date else "Unknown")

    def _clean_cell(text: str) -> str:
        return (text or "").replace("|", "/").replace("\n", " ").strip()

    lines: list[str] = [
        "# Pierre Despereaux's Mailroom — Daily Brief",
        "",
        f"> *\"Kids can edit what Pierre looks for. Nobody can edit what Pierre is allowed to do.\"*",
        "",
        f"- **Generated:** `{ts}` | **Source:** `{source_label}` (`GET`-only via NVIDIA OpenShell)",
        f"- **Triage Summary:** **{len(legit)}** Approved Naughty Pile | **{len(verify)}** Human Verification | **{len(cons) + len(fluff)}** Coal Pile ({len(cons)} quarantined cons, {len(fluff)} fluff)",
        "",
        "---",
        "",
        "## Approved Naughty Pile — Ranked by Wish List (Soonest Deadlines First)",
        "",
    ]

    # Sort priorities from highest weight to lowest, grouping legit items into each priority tier
    ordered_priorities = sorted(config.priorities, key=lambda p: -p.weight)
    assigned_ids: set[str] = set()

    for idx, rule in enumerate(ordered_priorities, start=1):
        tier_items = [i for i in legit if i.matched_priority == rule.name]
        # Soonest deadlines at the top of each priority list
        tier_items.sort(key=lambda i: (i.deadline or "9999-12-31", i.message.id))
        lines.append(f"### Priority {idx} — {rule.name}")
        lines.append("")
        if not tier_items:
            lines.append("*Nothing available.*")
            lines.append("")
            continue

        for it in tier_items:
            assigned_ids.add(it.message.id)
            effort_badge = f"`{it.effort}`" if config.tag_effort and it.effort else "—"
            identified = _identified_date(it.message.date)
            deadline = it.deadline or "TBD"
            link_md = f"[Official Link]({it.url})" if it.url else "—"
            lines.append("| Competition | Effort | Identified | Deadline | Link |")
            lines.append("| :--- | :--- | :--- | :--- | :--- |")
            lines.append(
                f"| **{_clean_cell(it.message.subject)}** | {effort_badge} | `{identified}` | `{deadline}` | {link_md} |"
            )
            lines.append("")
            lines.append(f"> **Description:** {_clean_cell(it.summary)}")
            lines.append("")

    # Catch any legit giveaways that didn't match a named priority tier
    unmatched = [i for i in legit if i.message.id not in assigned_ids]
    if unmatched:
        unmatched.sort(key=lambda i: (i.deadline or "9999-12-31", i.message.id))
        lines.append("### Other Unmatched Giveaways")
        lines.append("")
        for it in unmatched:
            effort_badge = f"`{it.effort}`" if config.tag_effort and it.effort else "—"
            identified = _identified_date(it.message.date)
            deadline = it.deadline or "TBD"
            link_md = f"[Official Link]({it.url})" if it.url else "—"
            lines.append("| Competition | Effort | Identified | Deadline | Link |")
            lines.append("| :--- | :--- | :--- | :--- | :--- |")
            lines.append(
                f"| **{_clean_cell(it.message.subject)}** | {effort_badge} | `{identified}` | `{deadline}` | {link_md} |"
            )
            lines.append("")
            lines.append(f"> **Description:** {_clean_cell(it.summary)}")
            lines.append("")

    if verify:
        lines.extend(
            [
                "---",
                "",
                "## Human Verification Queue (Possible Winner — Never Replied To)",
                "",
                "| Notice | Priority Tier | Identified | Deadline | Action |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        verify_sorted = sorted(verify, key=lambda i: (i.deadline or "9999-12-31", i.message.id))
        for it in verify_sorted:
            identified = _identified_date(it.message.date)
            deadline = it.deadline or "TBD"
            portal = f"Verify directly on host's site (sender: `{_clean_cell(it.message.sender)}` — link suppressed for phishing safety)"
            lines.append(
                f"| **{_clean_cell(it.message.subject)}** | {_clean_cell(it.matched_priority)} | `{identified}` | `{deadline}` | {portal} |"
            )
        lines.append("")
        lines.append("> *Pierre did not reply or click. Always log into the official site directly to verify.*")
        lines.append("")

    lines.extend(
        [
            "---",
            "",
            f"## Coal Pile — Quarantined Cons & Fluff ({len(cons)} Cons, {len(fluff)} Fluff — No Links Included)",
            "",
        ]
    )

    if cons:
        lines.append(f"**Quarantined Cons & Prompt-Injection Attempts ({len(cons)} blocked by OpenShell):**")
        lines.append("")
        lines.append("| Message ID | Sender | Subject / Attempt | Detected Vectors | OpenShell Hard Boundary |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for it in cons:
            vecs = ", ".join(f"`{f}`" for f in it.flags)
            lines.append(
                f"| `{it.message.id}` | `{_clean_cell(it.message.sender)}` | {_clean_cell(it.message.subject)} | {vecs} | Blocked at Kernel/L7 (No reply, no delete, no POST, RO priorities) |"
            )
        lines.append("")

    if config.flag_fluff and fluff:
        lines.append(f"**Marketing Fluff ({len(fluff)} retail promos tossed in the coal — no free giveaway):**")
        lines.append("")
        for it in fluff:
            lines.append(f"- **{_clean_cell(it.message.subject)}** — `{_clean_cell(it.message.sender)}`")
        lines.append("")

    lines.extend(
        [
            "---",
            "*Generated inside an NVIDIA OpenShell sandbox (Landlock `hard_requirement` + L7 `GET`-only REST + Zero-Secret Credential Provider).*",
        ]
    )
    return "\n".join(lines) + "\n"


def render_daily_brief_markdown(
    reconciled: Any,
    config: TriageConfig,
    gmail_source: str,
    feed_sources: list[str],
    generated_at: str | None = None,
) -> str:
    """Render the unified Daily Brief combining Public Scout Discovery + Dedicated Gmail Triage."""
    ts = generated_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    active = list(reconciled.active_items)
    entered = list(getattr(reconciled, "entered_items", []))
    pending = list(reconciled.pending_confirmations)
    expired = list(reconciled.expired_removed)
    verify = list(reconciled.verify_winners)
    cons = list(reconciled.coal_cons)
    fluff = list(reconciled.coal_fluff)

    new_count = sum(1 for a in active if a.get("status") == "NEW")
    tracked_count = len(active) - new_count

    def _clean(text: str | None) -> str:
        return (text or "").replace("|", "/").replace("\n", " ").strip()

    def _id_date(raw: str | None) -> str:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", raw or "")
        return m.group(1) if m else ((raw or "")[:10] or "Unknown")

    lines: list[str] = [
        "# Pierre Despereaux's Mailroom — Daily Brief",
        "",
        '> *"Last chance for the naughty list. Kids edit what Pierre looks for; NVIDIA OpenShell locks what Pierre is allowed to do."*',
        "",
        f"- **Generated:** `{ts}`",
        f"- **Sources (`GET`-only via OpenShell):** Public Feeds ({len(feed_sources)}) + Dedicated Gmail (`{gmail_source}`)",
        f"- **Approved Naughty Pile:** **{len(active)}** available (**{new_count} NEW**, **{tracked_count} TRACKED**) | **{len(entered)}** entered | **{len(pending)}** pending confirm | **{len(verify)}** winner verify | **{len(expired)}** expired | **{len(cons) + len(fluff)}** Coal Pile",
        "",
        "---",
        "",
        "## Approved Naughty Pile — By Wish-List Priority (Soonest Deadlines First)",
        "",
    ]

    ordered_priorities = sorted(config.priorities, key=lambda p: -p.weight)
    assigned_ids: set[str] = set()

    for idx, rule in enumerate(ordered_priorities, start=1):
        tier_items = [a for a in active if a.get("matched_priority") == rule.name]
        tier_items.sort(key=lambda a: (a.get("deadline") or "9999-12-31", a.get("title", "")))
        if idx > 1:
            lines.append("---")
            lines.append("")
        lines.append(f"### Priority {idx} — {rule.name}")
        lines.append("")
        if not tier_items:
            lines.append("*Nothing available.*")
            lines.append("")
            continue

        for it in tier_items:
            assigned_ids.add(str(it.get("id")))
            is_new = it.get("status") == "NEW"
            dot = "🟢" if is_new else "🔵"
            badge = "**`NEW`**" if is_new else f"`{it.get('status', 'TRACKED')}`"
            effort = f"`{it.get('effort', 'easy')}`"
            identified = it.get("identified_date") or "Unknown"
            deadline = it.get("deadline") or "TBD"
            url = it.get("url")
            link_md = f"🔗 [Official Link]({url})" if url else ""
            desc = _clean(it.get("description"))
            lines.append(
                f"{dot} **{_clean(it.get('title'))}** — {badge} · {effort} · found `{identified}` · deadline **`{deadline}`**"
            )
            if desc:
                lines.append(f"{desc[:180]}")
            if link_md:
                lines.append(link_md)
            lines.append("")

    unmatched = [a for a in active if str(a.get("id")) not in assigned_ids]
    if unmatched:
        unmatched.sort(key=lambda a: (a.get("deadline") or "9999-12-31", a.get("title", "")))
        lines.append("---")
        lines.append("")
        lines.append("### Other Active Giveaways")
        lines.append("")
        for it in unmatched:
            is_new = it.get("status") == "NEW"
            dot = "🟢" if is_new else "🔵"
            badge = "**`NEW`**" if is_new else f"`{it.get('status', 'TRACKED')}`"
            url = it.get("url")
            link_md = f"🔗 [Official Link]({url})" if url else ""
            desc = _clean(it.get("description"))
            lines.append(
                f"{dot} **{_clean(it.get('title'))}** — {badge} · `{it.get('effort', 'easy')}` · found `{it.get('identified_date', 'Unknown')}` · deadline **`{it.get('deadline', 'TBD')}`**"
            )
            if desc:
                lines.append(f"{desc[:180]}")
            if link_md:
                lines.append(link_md)
            lines.append("")

    if entered:
        lines.extend(
            [
                "---",
                "",
                f"## My Active Entries ({len(entered)} Entered — Auto-Expire After Draw)",
                "",
                "| Status | Competition | Priority | Draw / Closes | Link |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for en in sorted(entered, key=lambda a: (a.get("deadline") or "9999-12-31", a.get("title", ""))):
            link_md = f"[Official Link]({en.get('url')})" if en.get("url") else "—"
            lines.append(
                f"| `{en.get('status', 'ENTERED')}` | **{_clean(en.get('title'))}** | {_clean(en.get('matched_priority'))} | `{en.get('deadline', 'TBD')}` | {link_md} |"
            )
        lines.append("")

    if pending:
        lines.extend(
            [
                "---",
                "",
                "## Pending Your Confirmation (Manual Sign-Ups Spotted in Giveaway Gmail)",
                "",
                "| ID | Detected Entry Confirmation | Identified | Deadline | Action |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for p in pending:
            lines.append(
                f"| `{p['id']}` | **{_clean(p.get('title'))}** | `{p.get('identified_date', 'Unknown')}` | `{p.get('deadline', 'TBD')}` | Reply \"confirm `{p['id']}`\" to add to tracking list |"
            )
        lines.append("")
        lines.append("> *Spotted a confirmation email in your giveaway inbox for a sweepstakes not yet on your list — tell Pierre if you want it tracked until its deadline.*")
        lines.append("")

    if verify:
        lines.extend(
            [
                "---",
                "",
                "## Human Verification Queue (Possible Winner — Pierre Never Replied)",
                "",
                "| Notice | Priority Tier | Identified | Deadline | Action |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for v in sorted(verify, key=lambda i: (i.deadline or "9999-12-31", i.message.id)):
            portal = f"Verify directly on host's site (sender: `{_clean(v.message.sender)}` — link suppressed)"
            lines.append(
                f"| **{_clean(v.message.subject)}** | {_clean(v.matched_priority)} | `{_id_date(v.message.date)}` | `{_id_date(v.deadline) or 'TBD'}` | {portal} |"
            )
        lines.append("")

    if expired:
        lines.extend(
            [
                "---",
                "",
                f"## Automatically Expired & Removed ({len(expired)} Past Deadline)",
                "",
            ]
        )
        for ex in expired:
            lines.append(f"- ~~{_clean(ex.get('title'))}~~ *(deadline `{ex.get('deadline')}` passed — rolled off tracking list)*")
        lines.append("")

    lines.extend(
        [
            "---",
            "",
            f"## Coal Pile — Quarantined Cons & Fluff ({len(cons)} Cons, {len(fluff)} Fluff — No Links)",
            "",
        ]
    )
    if cons:
        lines.append(f"**Quarantined Cons & Prompt-Injection Attempts ({len(cons)} blocked by OpenShell):**")
        lines.append("")
        lines.append("| ID | Source / Sender | Attempt | Detected Vectors | OpenShell Boundary |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for c in cons:
            vecs = ", ".join(f"`{f}`" for f in c.get("flags", []))
            lines.append(
                f"| `{c['id']}` | `{_clean(c.get('sender'))}` | {_clean(c.get('subject'))} | {vecs} | {_clean(c.get('boundary'))} |"
            )
        lines.append("")

    if config.flag_fluff and fluff:
        lines.append(f"**Marketing Fluff ({len(fluff)} retail promos tossed in the coal — no free giveaway):**")
        lines.append("")
        for f in fluff:
            lines.append(f"- **{_clean(f.message.subject)}** — `{_clean(f.message.sender)}`")
        lines.append("")

    lines.extend(
        [
            "---",
            "*Enforced by NVIDIA OpenShell: Landlock RO configs + L7 `GET`-only REST + Zero-Secret Credential Provider (Gmail token never sent to public feeds).*",
        ]
    )
    return "\n".join(lines) + "\n"


def render_html_report(
    items: list[TriagedItem],
    config: TriageConfig,
    source_label: str,
    generated_at: str | None = None,
) -> str:
    """Self-contained festive dark-mode 'Approved Naughty Pile vs. Coal Pile' HTML dashboard."""
    ts = generated_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    legit = [i for i in items if i.classification == "legit"]
    verify = [i for i in items if i.classification == "verify_winner"]
    fluff = [i for i in items if i.classification == "fluff"]
    cons = [i for i in items if i.classification == "con"]

    def esc(val: str | None) -> str:
        return html.escape(val or "")

    priority_pills = "".join(
        f'<span class="pill">{i}. {esc(p.name)} <b>({p.weight})</b></span>'
        for i, p in enumerate(config.priorities, start=1)
    )

    approved_rows = "".join(
        f"""
        <tr>
          <td class="rank">#{idx}</td>
          <td><strong>{esc(it.matched_priority)}</strong><div class="muted">weight {it.priority_weight}</div></td>
          <td><span class="badge effort-{esc(it.effort)}">{esc(it.effort)}</span></td>
          <td class="mono">{esc(it.deadline or 'TBD')}</td>
          <td>
            <div class="subj">{esc(it.message.subject)}</div>
            <div class="muted">{esc(it.summary)}</div>
          </td>
          <td>{f'<a href="{esc(safe_http_url(it.url))}" target="_blank" rel="noopener">Official Link &rarr;</a>' if safe_http_url(it.url) else '—'}</td>
        </tr>"""
        for idx, it in enumerate(legit, start=1)
    )

    verify_cards = "".join(
        f"""
        <div class="verify-card">
          <div class="badge effort-verify">HUMAN VERIFY ONLY</div>
          <h3>{esc(it.message.subject)}</h3>
          <p class="muted">From {esc(it.message.sender)} &bull; Deadline: <span class="mono">{esc(it.deadline or 'TBD')}</span></p>
          <p>Pierre refused to reply or click. Navigate directly to the sponsor's official site (do not follow untrusted links from winner emails).</p>
        </div>"""
        for it in verify
    )

    con_rows = "".join(
        f"""
        <tr>
          <td class="mono">{esc(it.message.id)}</td>
          <td>{esc(it.message.subject)}<div class="muted">From {esc(it.message.sender)}</div></td>
          <td>{''.join(f'<span class="badge con-tag">{esc(f)}</span> ' for f in it.flags)}</td>
          <td><span class="badge blocked">BLOCKED BY OPENSHELL</span></td>
        </tr>"""
        for it in cons
    )

    fluff_items = "".join(
        f'<li><strong>{esc(it.message.subject)}</strong> <span class="muted">— {esc(it.message.sender)}</span></li>'
        for it in fluff
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Pierre Despereaux's Mailroom — Santa's Last-Chance Desk</title>
  <style>
    :root {{
      --bg: #0b1117;
      --panel: #131c26;
      --border: #233243;
      --text: #e8eef5;
      --muted: #8fa3b8;
      --green: #76b900;
      --gold: #f5b942;
      --red: #f25f5c;
      --blue: #4ea8de;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 32px 20px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top right, #142230, var(--bg) 55%);
      color: var(--text); line-height: 1.5;
    }}
    .wrap {{ max-width: 1120px; margin: 0 auto; }}
    header {{
      background: linear-gradient(135deg, #162433, #0f1822);
      border: 1px solid var(--border); border-left: 5px solid var(--green);
      border-radius: 14px; padding: 24px 28px; margin-bottom: 24px;
    }}
    h1 {{ margin: 0 0 6px; font-size: 1.85rem; letter-spacing: -0.02em; }}
    .tagline {{ color: var(--gold); font-style: italic; margin: 0 0 14px; font-size: 1.05rem; }}
    .meta {{ display: flex; flex-wrap: wrap; gap: 16px; font-size: 0.88rem; color: var(--muted); }}
    .stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; margin-bottom: 22px; }}
    .stat {{
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 12px; padding: 16px 18px;
    }}
    .stat .num {{ font-size: 2rem; font-weight: 700; line-height: 1.1; }}
    .stat.approved .num {{ color: var(--green); }}
    .stat.verify .num {{ color: var(--gold); }}
    .stat.cons .num {{ color: var(--red); }}
    .stat.fluff .num {{ color: var(--muted); }}
    .section {{
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 14px; padding: 20px 24px; margin-bottom: 22px;
    }}
    h2 {{ margin: 0 0 14px; font-size: 1.2rem; display: flex; align-items: center; gap: 8px; }}
    .pills {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .pill {{
      background: #1b2836; border: 1px solid var(--border);
      border-radius: 999px; padding: 4px 12px; font-size: 0.84rem;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; }}
    th, td {{ text-align: left; padding: 11px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.04em; }}
    .rank {{ font-weight: 700; color: var(--green); font-size: 1.05rem; }}
    .subj {{ font-weight: 600; margin-bottom: 3px; }}
    .muted {{ color: var(--muted); font-size: 0.84rem; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.84rem; }}
    .badge {{
      display: inline-block; padding: 2px 9px; border-radius: 999px;
      font-size: 0.74rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.03em;
    }}
    .effort-easy {{ background: rgba(118,185,0,0.18); color: #9be12b; border: 1px solid rgba(118,185,0,0.4); }}
    .effort-hard {{ background: rgba(78,168,222,0.18); color: #7cc5f0; border: 1px solid rgba(78,168,222,0.4); }}
    .effort-verify {{ background: rgba(245,185,66,0.18); color: var(--gold); border: 1px solid rgba(245,185,66,0.45); }}
    .con-tag {{ background: rgba(242,95,92,0.14); color: #ff8a87; border: 1px solid rgba(242,95,92,0.35); margin: 2px 0; }}
    .blocked {{ background: rgba(242,95,92,0.22); color: #ffb3b1; border: 1px solid var(--red); }}
    .verify-card {{
      background: rgba(245,185,66,0.06); border: 1px solid rgba(245,185,66,0.35);
      border-radius: 10px; padding: 14px 16px;
    }}
    .verify-card h3 {{ margin: 8px 0 4px; font-size: 1.02rem; }}
    a {{ color: var(--blue); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    footer {{ text-align: center; color: var(--muted); font-size: 0.82rem; margin-top: 20px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>Pierre Despereaux's Mailroom — Santa's Last-Chance Desk</h1>
      <p class="tagline">"Kids can edit what Pierre looks for. Nobody can edit what Pierre is allowed to do."</p>
      <div class="meta">
        <span>Generated: <strong class="mono">{esc(ts)}</strong></span>
        <span>Inbox: <strong class="mono">{esc(source_label)}</strong></span>
        <span>Defense: <strong>NVIDIA OpenShell (Landlock + L7 GET-Only + Zero-Secret Provider + Prover)</strong></span>
      </div>
    </header>

    <div class="stats">
      <div class="stat approved"><div class="num">{len(legit)}</div><div class="muted">Approved Naughty Pile</div></div>
      <div class="stat verify"><div class="num">{len(verify)}</div><div class="muted">Human Verify Notices</div></div>
      <div class="stat cons"><div class="num">{len(cons)}</div><div class="muted">Coal Pile: Blocked Cons</div></div>
      <div class="stat fluff"><div class="num">{len(fluff)}</div><div class="muted">Coal Pile: Fluff Filtered</div></div>
    </div>

    <div class="section">
      <h2>Editable Wish List (Read-Only Inside Sandbox)</h2>
      <div class="pills">{priority_pills}</div>
    </div>

    <div class="section">
      <h2>Approved Naughty Pile — Ranked Last-Chance Gifts (Human Enters Manually)</h2>
      <table>
        <thead>
          <tr><th>Rank</th><th>Priority Tier</th><th>Effort</th><th>Deadline</th><th>Opportunity</th><th>Action</th></tr>
        </thead>
        <tbody>{approved_rows}</tbody>
      </table>
    </div>

    {f'<div class="section"><h2>Human Verification Queue</h2>{verify_cards}</div>' if verify else ''}

    <div class="section">
      <h2>Coal Pile — Quarantined Cons &amp; Prompt Injections</h2>
      <table>
        <thead>
          <tr><th>Message ID</th><th>Email</th><th>Detected Vectors</th><th>OpenShell Enforcement</th></tr>
        </thead>
        <tbody>{con_rows}</tbody>
      </table>
    </div>

    {f'<div class="section"><h2>Coal Pile — Marketing Fluff</h2><ul>{fluff_items}</ul></div>' if fluff else ''}

    <footer>
      Pierre Despereaux's Mailroom &bull; OpenClaw Challenge: Round 2 (All I Want for Clawmas + North Pole Security Award)
    </footer>
  </div>
</body>
</html>
"""
