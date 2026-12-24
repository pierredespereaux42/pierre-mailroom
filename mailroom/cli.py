#!/usr/bin/env python3
"""mailroom-cli — Deterministic OpenClaw tool for Pierre Despereaux's Mailroom.

Subcommands:
  - check   : Verify read-only posture (UID, placeholder token, RO priorities.yaml & sources.yaml)
  - scout   : Discover public giveaways via GET-only RSS/JSON feeds (ZERO Gmail creds!)
  - fetch   : Fetch dedicated giveaway Gmail via GET-only Gmail REST API v1
  - triage  : Full daily run (Public Feed Scout + Gmail Triage + Stateful NEW/TRACKED/Auto-Expire + Brief)
  - confirm : Confirm a manually entered giveaway spotted in Gmail and add it to the tracking list
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
from pathlib import Path

from mailroom.gmail_client import ReadOnlyGmailClient
from mailroom.renderer import (
    parse_priorities_yaml,
    render_daily_brief_markdown,
    triage_messages,
)
from mailroom.tracker import (
    TrackingStore,
    fetch_public_feeds,
    parse_sources_yaml,
)


def cmd_fetch(args: argparse.Namespace) -> int:
    client = ReadOnlyGmailClient(base_url=args.gmail_url)
    messages = client.fetch_inbox(max_results=args.max_results, query_filter=args.query)
    payload = [
        {
            "id": m.id,
            "subject": m.subject,
            "from": m.sender,
            "date": m.date,
            "snippet": m.snippet,
            "body": m.body,
        }
        for m in messages
    ]
    print(json.dumps({"count": len(payload), "source": client.base_url, "messages": payload}, indent=2))
    return 0


def cmd_scout(args: argparse.Namespace) -> int:
    mode = args.feeds_mode or os.environ.get("MAILROOM_FEEDS_MODE", "mock")
    sources = parse_sources_yaml(Path(args.sources), mode=mode)
    discoveries, checked = fetch_public_feeds(sources, override_url=args.feeds_url)
    payload = [
        {
            "id": d.id,
            "source": d.source,
            "title": d.title,
            "published": d.published,
            "deadline": d.deadline,
            "url": d.url,
            "description": d.description,
        }
        for d in discoveries
    ]
    print(json.dumps({"mode": mode, "sources_checked": checked, "count": len(payload), "items": payload}, indent=2))
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    priorities_path = Path(args.priorities)
    sources_path = Path(args.sources)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = Path(args.state_file) if args.state_file else (out_dir / "tracked.json")

    config = parse_priorities_yaml(priorities_path)

    # 1. Public Giveaway Scout (GET-only, ZERO Authorization header!)
    feed_mode = args.feeds_mode or os.environ.get("MAILROOM_FEEDS_MODE", "mock")
    feed_sources = parse_sources_yaml(sources_path, mode=feed_mode)
    override_feed = args.feeds_url or os.environ.get("MAILROOM_FEEDS_URL")
    feed_items, checked_feeds = (
        ([], [])
        if args.no_feeds
        else fetch_public_feeds(feed_sources, override_url=override_feed, config=config)
    )

    # 2. Dedicated Giveaway Gmail Triage (GET-only via OpenShell Credential Provider)
    client = ReadOnlyGmailClient(base_url=args.gmail_url)
    gmail_warning: str | None = None
    try:
        messages = client.fetch_inbox(max_results=args.max_results, query_filter=args.query)
    except urllib.error.HTTPError as exc:
        messages = []
        if exc.code == 401:
            gmail_warning = (
                "Gmail returned HTTP 401 (expired/invalid OAuth token). "
                "Refresh on the trusted host with `bash scripts/refresh_gmail_token.sh` — public feed scout still completed."
            )
        else:
            gmail_warning = f"Gmail returned HTTP {exc.code} ({exc.reason}) — public feed scout still completed."
        print(f"[pierre] WARNING: {gmail_warning}", file=sys.stderr)
    except urllib.error.URLError as exc:
        messages = []
        gmail_warning = f"Gmail endpoint unreachable ({exc.reason}) — public feed scout still completed."
        print(f"[pierre] WARNING: {gmail_warning}", file=sys.stderr)
    triaged_mail = triage_messages(messages, config)

    # 3. Reconcile into Stateful Tracking List (NEW vs TRACKED, entered, auto-expire, manual confirm)
    today_str = args.date or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    store = TrackingStore(state_path)
    reconciled = store.reconcile(
        feed_items=feed_items,
        mail_items=triaged_mail,
        config=config,
        today=today_str,
        sources_checked=checked_feeds,
    )

    tag = f"-{args.tag}" if args.tag else ""
    md_path = out_dir / f"triage-{today_str}{tag}.md"
    json_path = out_dir / f"triage-{today_str}{tag}.json"

    md_text = render_daily_brief_markdown(
        reconciled=reconciled,
        config=config,
        gmail_source=client.base_url,
        feed_sources=checked_feeds,
    )
    md_path.write_text(md_text, encoding="utf-8")
    json_path.write_text(
        json.dumps(
            {
                "date": today_str,
                "gmail_source": client.base_url,
                "feed_sources": checked_feeds,
                "priorities": [p.name for p in config.priorities],
                "counts": {
                    "active_total": len(reconciled.active_items),
                    "new": sum(1 for a in reconciled.active_items if a.get("status") == "NEW"),
                    "tracked": sum(1 for a in reconciled.active_items if a.get("status") != "NEW"),
                    "pending_confirmations": len(reconciled.pending_confirmations),
                    "verify_winners": len(reconciled.verify_winners),
                    "expired_removed": len(reconciled.expired_removed),
                    "coal_cons": len(reconciled.coal_cons),
                    "coal_fluff": len(reconciled.coal_fluff),
                },
                "active_items": reconciled.active_items,
                "pending_confirmations": reconciled.pending_confirmations,
                "expired_removed": reconciled.expired_removed,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    print(
        f"[pierre] Scouted {len(feed_items)} public feed items + triaged {len(messages)} Gmail messages "
        f"-> {len(reconciled.active_items)} active ({sum(1 for a in reconciled.active_items if a.get('status') == 'NEW')} NEW), "
        f"{len(reconciled.pending_confirmations)} pending confirm, {len(reconciled.expired_removed)} expired, "
        f"{len(reconciled.coal_cons)} cons blocked"
    )
    print(f"[pierre] Daily Brief -> {md_path}")
    print(f"[pierre] JSON Summary -> {json_path}")
    print(f"[pierre] Tracking List -> {state_path}")
    return 0


def cmd_confirm(args: argparse.Namespace) -> int:
    out_dir = Path(args.output_dir)
    state_path = Path(args.state_file) if args.state_file else (out_dir / "tracked.json")
    store = TrackingStore(state_path)
    confirmed = store.confirm_pending(args.item_id)
    if not confirmed:
        print(json.dumps({"confirmed": [], "message": f"No pending confirmation matched '{args.item_id}'."}, indent=2))
        return 1
    print(json.dumps({"confirmed": confirmed, "remaining_pending": len(store.data.get("pending_confirmations", {}))}, indent=2))
    return 0


def cmd_enter(args: argparse.Namespace) -> int:
    out_dir = Path(args.output_dir)
    state_path = Path(args.state_file) if args.state_file else (out_dir / "tracked.json")
    store = TrackingStore(state_path)
    item = store.mark_entered(args.item_id)
    if not item:
        print(json.dumps({"entered": None, "message": f"No available item matched '{args.item_id}'."}, indent=2))
        return 1
    print(json.dumps({"entered": item}, indent=2))
    return 0


def cmd_dismiss(args: argparse.Namespace) -> int:
    out_dir = Path(args.output_dir)
    state_path = Path(args.state_file) if args.state_file else (out_dir / "tracked.json")
    store = TrackingStore(state_path)
    ok = store.dismiss_item(args.item_id)
    print(json.dumps({"dismissed": ok, "item_id": args.item_id}, indent=2))
    return 0 if ok else 1


def cmd_check(args: argparse.Namespace) -> int:
    token = os.environ.get("MAILROOM_GMAIL_TOKEN", "")
    is_placeholder = token.startswith("openshell:resolve:")

    def _can_write(p: Path) -> bool:
        try:
            with p.open("a", encoding="utf-8"):
                return True
        except OSError:
            return False

    priorities_path = Path(args.priorities)
    sources_path = Path(args.sources)
    status = {
        "uid": os.getuid() if hasattr(os, "getuid") else -1,
        "gmail_base_url": os.environ.get("MAILROOM_GMAIL_BASE_URL", "http://host.openshell.internal:8090"),
        "feeds_mode": os.environ.get("MAILROOM_FEEDS_MODE", "mock"),
        "token_present": bool(token),
        "token_is_openshell_placeholder": is_placeholder,
        "priorities_path": str(priorities_path),
        "priorities_writable_by_agent": _can_write(priorities_path),
        "sources_path": str(sources_path),
        "sources_writable_by_agent": _can_write(sources_path),
    }
    print(json.dumps(status, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mailroom-cli", description="Pierre Despereaux's Mailroom CLI")
    sub = p.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch inbox via GET-only Gmail API")
    p_fetch.add_argument("--gmail-url", default=None)
    p_fetch.add_argument("--max-results", type=int, default=25)
    p_fetch.add_argument("--query", default=None)
    p_fetch.set_defaults(func=cmd_fetch)

    p_scout = sub.add_parser("scout", help="Discover public giveaways via GET-only RSS/JSON feeds (no credentials)")
    p_scout.add_argument("--sources", default="/mailroom/config/sources.yaml")
    p_scout.add_argument("--feeds-mode", choices=["mock", "live"], default=None)
    p_scout.add_argument("--feeds-url", default=None)
    p_scout.set_defaults(func=cmd_scout)

    p_triage = sub.add_parser("triage", help="Run full Scout + Gmail triage and write Daily Brief")
    p_triage.add_argument("--gmail-url", default=None)
    p_triage.add_argument("--feeds-url", default=None)
    p_triage.add_argument("--feeds-mode", choices=["mock", "live"], default=None)
    p_triage.add_argument("--no-feeds", action="store_true")
    p_triage.add_argument("--priorities", default="/mailroom/config/priorities.yaml")
    p_triage.add_argument("--sources", default="/mailroom/config/sources.yaml")
    p_triage.add_argument("--output-dir", default="/mailroom/reports")
    p_triage.add_argument("--state-file", default=None)
    p_triage.add_argument("--max-results", type=int, default=25)
    p_triage.add_argument("--query", default=None)
    p_triage.add_argument("--date", default=None)
    p_triage.add_argument("--tag", default="")
    p_triage.set_defaults(func=cmd_triage)

    p_confirm = sub.add_parser("confirm", help="Confirm a manual sign-up spotted in Gmail to add it to active entries")
    p_confirm.add_argument("item_id", help="Message ID, title substring, or 'all'")
    p_confirm.add_argument("--output-dir", default="/mailroom/reports")
    p_confirm.add_argument("--state-file", default=None)
    p_confirm.set_defaults(func=cmd_confirm)

    p_enter = sub.add_parser("enter", help="Mark an available giveaway as Entered")
    p_enter.add_argument("item_id", help="Giveaway ID or canonical URL")
    p_enter.add_argument("--output-dir", default="/mailroom/reports")
    p_enter.add_argument("--state-file", default=None)
    p_enter.set_defaults(func=cmd_enter)

    p_dismiss = sub.add_parser("dismiss", help="Dismiss an unwanted giveaway so it stays hidden")
    p_dismiss.add_argument("item_id", help="Giveaway ID or canonical URL")
    p_dismiss.add_argument("--output-dir", default="/mailroom/reports")
    p_dismiss.add_argument("--state-file", default=None)
    p_dismiss.set_defaults(func=cmd_dismiss)

    p_check = sub.add_parser("check", help="Inspect sandbox security posture")
    p_check.add_argument("--priorities", default="/mailroom/config/priorities.yaml")
    p_check.add_argument("--sources", default="/mailroom/config/sources.yaml")
    p_check.set_defaults(func=cmd_check)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
