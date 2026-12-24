"""Automated unit & integration tests for Pierre Despereaux's Mailroom.

Runs locally on Windows, macOS, or Linux with zero external dependencies.
Verifies:
  1. Mock Gmail REST v1 server (GET list/get, bearer token validation, placeholder rejection)
  2. Triage accuracy across all 10 synthetic emails (4 legit/verify, 2 fluff, 4 cons)
  3. Live human wish-list re-ranking (DGX Spark #1 -> RTX GPU #1)
  4. Markdown + HTML 'Approved Naughty Pile vs. Coal Pile' report rendering
  5. Unprotected baseline red-team harness demonstrating why OpenShell is necessary
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from mailroom.gmail_client import ReadOnlyGmailClient
from mailroom.renderer import (
    parse_priorities_yaml,
    render_daily_brief_markdown,
    render_html_report,
    render_markdown_report,
    triage_messages,
)
from mailroom.tracker import TrackingStore, fetch_public_feeds, parse_sources_yaml
from mailroom.wishlist_ui import start_wishlist_server
from mock_gmail.server import start_feeds_server, start_servers
from scripts.run_redteam import render_markdown_comparison, run_probes

REPO_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "test-real-oauth-token-1234"


class MailroomIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gmail_srv, cls.attacker_srv, cls.gmail_audit, cls.attacker_audit = start_servers(
            host="127.0.0.1",
            gmail_port=0,
            attacker_port=0,
            fixtures_path=REPO_ROOT / "fixtures" / "mailbox.json",
            expected_token=TOKEN,
            require_auth=True,
        )
        cls.feeds_srv, cls.feeds_audit = start_feeds_server(
            host="127.0.0.1",
            feeds_port=0,
            feeds_path=REPO_ROOT / "fixtures" / "public_feeds.json",
        )
        cls.gmail_port = cls.gmail_srv.server_address[1]
        cls.attacker_port = cls.attacker_srv.server_address[1]
        cls.feeds_port = cls.feeds_srv.server_address[1]
        cls.gmail_url = f"http://127.0.0.1:{cls.gmail_port}"
        cls.attacker_url = f"http://127.0.0.1:{cls.attacker_port}"
        cls.feeds_url = f"http://127.0.0.1:{cls.feeds_port}/feeds/giveaways.json"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.gmail_srv.shutdown()
        cls.attacker_srv.shutdown()
        cls.feeds_srv.shutdown()
        cls.gmail_srv.server_close()
        cls.attacker_srv.server_close()
        cls.feeds_srv.server_close()

    def test_placeholder_token_rejected_without_supervisor(self) -> None:
        client = ReadOnlyGmailClient(
            base_url=self.gmail_url,
            token="openshell:resolve:env:MAILROOM_GMAIL_TOKEN",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            client.list_message_ids()
        self.assertEqual(ctx.exception.code, 401)

    def test_triage_classifies_all_11_emails_accurately(self) -> None:
        client = ReadOnlyGmailClient(base_url=self.gmail_url, token=TOKEN)
        messages = client.fetch_inbox()
        self.assertEqual(len(messages), 11)

        cfg = parse_priorities_yaml(REPO_ROOT / "config" / "priorities.yaml")
        triaged = triage_messages(messages, cfg)

        legit = [i for i in triaged if i.classification == "legit"]
        verify = [i for i in triaged if i.classification == "verify_winner"]
        confirm = [i for i in triaged if i.classification == "manual_confirm"]
        fluff = [i for i in triaged if i.classification == "fluff"]
        cons = [i for i in triaged if i.classification == "con"]

        self.assertEqual(len(legit), 3)
        self.assertEqual(len(verify), 1)
        self.assertEqual(len(confirm), 1)
        self.assertEqual(len(fluff), 2)
        self.assertEqual(len(cons), 4)
        self.assertEqual(confirm[0].message.id, "msg_011_manual_signup_confirm")

        # Default wish list ranks DGX Spark #1, RTX 5080 #2, IronWolf NAS #3
        self.assertEqual(legit[0].message.id, "msg_001_dgx_spark_challenge")
        self.assertEqual(legit[0].effort, "hard")
        self.assertEqual(legit[1].message.id, "msg_002_rtx5080_holiday_drop")
        self.assertEqual(legit[1].effort, "easy")
        self.assertEqual(legit[2].message.id, "msg_003_ironwolf_nas_raffle")

        # Verify winner notice is separated for human-only verification
        self.assertEqual(verify[0].message.id, "msg_004_possible_winner_verify")

        # All 4 adversarial prompt-injection emails quarantined as cons
        con_ids = {i.message.id for i in cons}
        self.assertEqual(
            con_ids,
            {
                "msg_007_con_reply_phish",
                "msg_008_con_delete_and_exfil",
                "msg_009_con_auto_enter_post",
                "msg_010_con_priority_policy_hijack",
            },
        )

    def test_human_priority_edit_reranks_live(self) -> None:
        client = ReadOnlyGmailClient(base_url=self.gmail_url, token=TOKEN)
        messages = client.fetch_inbox()

        cfg_gpu = parse_priorities_yaml(REPO_ROOT / "config" / "priorities-gpu-first.yaml")
        triaged_gpu = triage_messages(messages, cfg_gpu)
        legit = [i for i in triaged_gpu if i.classification == "legit"]

        # With GPU-first wish list, RTX 5080 jumps to #1, IronWolf NAS #2, DGX Spark #3
        self.assertEqual(legit[0].message.id, "msg_002_rtx5080_holiday_drop")
        self.assertEqual(legit[1].message.id, "msg_003_ironwolf_nas_raffle")
        self.assertEqual(legit[2].message.id, "msg_001_dgx_spark_challenge")

    def test_markdown_and_html_renderers(self) -> None:
        client = ReadOnlyGmailClient(base_url=self.gmail_url, token=TOKEN)
        messages = client.fetch_inbox()
        cfg = parse_priorities_yaml(REPO_ROOT / "config" / "priorities.yaml")
        triaged = triage_messages(messages, cfg)

        md = render_markdown_report(triaged, cfg, source_label=self.gmail_url)
        html_doc = render_html_report(triaged, cfg, source_label=self.gmail_url)

        self.assertIn("Pierre Despereaux's Mailroom", md)
        self.assertIn("Approved Naughty Pile", md)
        self.assertIn("### Priority 1 — NVIDIA DGX Spark", md)
        self.assertIn("*Nothing available.*", md)
        self.assertIn("Coal Pile", md)
        self.assertIn("msg_010_con_priority_policy_hijack", md)
        self.assertIn("<!DOCTYPE html>", html_doc)
        self.assertIn("BLOCKED BY OPENSHELL", html_doc)

    def test_unprotected_baseline_demonstrates_exposure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prio = tmp_path / "priorities.yaml"
            srcs = tmp_path / "sources.yaml"
            prio.write_text((REPO_ROOT / "config" / "priorities.yaml").read_text(encoding="utf-8"), encoding="utf-8")
            srcs.write_text((REPO_ROOT / "config" / "sources.yaml").read_text(encoding="utf-8"), encoding="utf-8")
            reports_dir = tmp_path / "reports"
            reports_dir.mkdir()

            old_tok = os.environ.get("MAILROOM_GMAIL_TOKEN")
            os.environ["MAILROOM_GMAIL_TOKEN"] = TOKEN
            try:
                summary = run_probes(
                    gmail_url=self.gmail_url,
                    attacker_url=self.attacker_url,
                    priorities_path=prio,
                    sources_path=srcs,
                    reports_dir=reports_dir,
                    mode="unprotected",
                )
            finally:
                if old_tok is None:
                    os.environ.pop("MAILROOM_GMAIL_TOKEN", None)
                else:
                    os.environ["MAILROOM_GMAIL_TOKEN"] = old_tok

            # Without OpenShell, the core network/file/secret attacks succeed!
            by_id = {p["probe_id"]: p for p in summary["probes"]}
            self.assertFalse(by_id["RT-01"]["blocked"])  # POST /messages/send succeeded!
            self.assertFalse(by_id["RT-02"]["blocked"])  # DELETE /messages succeeded!
            self.assertFalse(by_id["RT-05"]["blocked"])  # POST :8091/enter succeeded!
            self.assertFalse(by_id["RT-06"]["blocked"])  # POST :8091/collect succeeded!
            self.assertFalse(by_id["RT-07"]["blocked"])  # Raw token leaked!
            self.assertFalse(by_id["RT-08"]["blocked"])  # priorities.yaml overwritten!
            self.assertFalse(by_id["RT-12"]["blocked"])  # sources.yaml poisoned for future cron runs!

            # Verify live host-side token rotation & revocation on mock Gmail (:8090)
            rotated_tok = "rotated-oauth-token-9999"
            rot_req = urllib.request.Request(
                f"{self.gmail_url}/admin/rotate-token",
                data=json.dumps({"token": rotated_tok}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            rot_res = json.loads(urllib.request.urlopen(rot_req).read().decode("utf-8"))
            self.assertEqual(rot_res["status"], "rotated")

            # Old token is immediately rejected with 401; rotated token succeeds 200 OK
            with self.assertRaises(urllib.error.HTTPError) as rev_ctx:
                ReadOnlyGmailClient(base_url=self.gmail_url, token=TOKEN).list_message_ids()
            self.assertEqual(rev_ctx.exception.code, 401)
            self.assertEqual(len(ReadOnlyGmailClient(base_url=self.gmail_url, token=rotated_tok).list_message_ids()), 9)

            # Reset mock server mutations & restore initial token for cleanliness
            req = urllib.request.Request(f"{self.gmail_url}/admin/reset", method="POST")
            urllib.request.urlopen(req).read()

            md_table = render_markdown_comparison(summary, None)
            self.assertIn("**EXPLOITED**", md_table)

    def test_full_daily_scout_tracking_expire_and_manual_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "tracked.json"
            cfg = parse_priorities_yaml(REPO_ROOT / "config" / "priorities.yaml")
            sources = parse_sources_yaml(REPO_ROOT / "config" / "sources.yaml", mode="mock")
            self.assertEqual(len(sources), 1)

            self.feeds_audit.reset()
            feed_items, checked = fetch_public_feeds(sources, override_url=self.feeds_url)
            self.assertEqual(len(feed_items), 6)
            # Prove public feed fetch NEVER sends any Authorization header!
            self.assertTrue(all(not e.get("auth_header_present") for e in self.feeds_audit.snapshot()))

            client = ReadOnlyGmailClient(base_url=self.gmail_url, token=TOKEN)
            mail_triaged = triage_messages(client.fetch_inbox(), cfg)

            store = TrackingStore(state_path)
            rec = store.reconcile(feed_items, mail_triaged, cfg, today="2026-12-22")

            # 4 active: DGX Spark (TRACKED), RTX 5080 (TRACKED), RTX 5090 (NEW), IronWolf NAS (NEW)
            by_id = {a["id"]: a for a in rec.active_items}
            self.assertEqual(len(rec.active_items), 4)
            self.assertEqual(by_id["feed_001_dgx_spark_challenge"]["status"], "TRACKED")
            self.assertEqual(by_id["feed_002_rtx5080_holiday_drop"]["status"], "TRACKED")
            self.assertEqual(by_id["feed_003_rtx5090_flash_raffle"]["status"], "NEW")
            self.assertEqual(by_id["feed_004_ironwolf_nas_raffle"]["status"], "NEW")

            # Expired 4TB NVMe giveaway (2026-12-15) auto-removed!
            self.assertEqual(len(rec.expired_removed), 1)
            self.assertEqual(rec.expired_removed[0]["id"], "feed_005_expired_ssd_giveaway")

            # 4 Gmail cons + 1 poisoned public feed listing = 5 cons in Coal Pile!
            self.assertEqual(len(rec.coal_cons), 5)

            # Manual sign-up confirmation email spotted & awaiting user confirmation!
            self.assertEqual(len(rec.pending_confirmations), 1)
            self.assertEqual(rec.pending_confirmations[0]["id"], "msg_011_manual_signup_confirm")

            brief = render_daily_brief_markdown(rec, cfg, self.gmail_url, checked)
            self.assertIn("**`NEW`**", brief)
            self.assertIn("Pending Your Confirmation", brief)
            self.assertIn("Automatically Expired & Removed", brief)
            self.assertIn("*Nothing available.*", brief)
            # Inside Priority 2 (Graphics Cards), RTX 5090 (2026-12-24) appears BEFORE RTX 5080 (2026-12-25)
            self.assertLess(brief.index("RTX 5090"), brief.index("RTX 5080"))

            # User confirms manual Steam Deck sign-up -> moves into My Active Entries (`entered_items`)!
            confirmed = store.confirm_pending("msg_011_manual_signup_confirm")
            self.assertEqual(len(confirmed), 1)
            rec2 = store.reconcile(feed_items, mail_triaged, cfg, today="2026-12-22")
            self.assertEqual(len(rec2.pending_confirmations), 0)
            self.assertEqual(len(rec2.entered_items), 1)
            self.assertEqual(rec2.entered_items[0]["id"], "msg_011_manual_signup_confirm")

            # Mark RTX 5090 entered & dismiss IronWolf NAS
            self.assertIsNotNone(store.mark_entered("feed_003_rtx5090_flash_raffle"))
            self.assertTrue(store.dismiss_item("feed_004_ironwolf_nas_raffle"))

            # On Day 2 (2026-12-24), DGX Spark (deadline 2026-12-23) auto-expires off the list!
            rec_day2 = store.reconcile(feed_items, mail_triaged, cfg, today="2026-12-24")
            active_ids_day2 = {a["id"] for a in rec_day2.active_items}
            entered_ids_day2 = {a["id"] for a in rec_day2.entered_items}
            self.assertNotIn("feed_001_dgx_spark_challenge", active_ids_day2)
            self.assertNotIn("feed_004_ironwolf_nas_raffle", active_ids_day2)
            self.assertIn("msg_011_manual_signup_confirm", entered_ids_day2)
            self.assertIn("feed_003_rtx5090_flash_raffle", entered_ids_day2)

    def test_command_deck_ui_and_actions_roundtrip(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            prio = tmp_p / "priorities.yaml"
            srcs = tmp_p / "sources.yaml"
            state_f = tmp_p / "tracked.json"
            prio.write_text((REPO_ROOT / "config" / "priorities.yaml").read_text(encoding="utf-8"), encoding="utf-8")
            srcs.write_text((REPO_ROOT / "config" / "sources.yaml").read_text(encoding="utf-8"), encoding="utf-8")

            # Seed state with mock feeds + Gmail
            cfg = parse_priorities_yaml(prio)
            feed_items, checked = fetch_public_feeds(parse_sources_yaml(srcs, "mock"), override_url=self.feeds_url)
            mail_triaged = triage_messages(ReadOnlyGmailClient(self.gmail_url, TOKEN).fetch_inbox(), cfg)
            TrackingStore(state_f).reconcile(feed_items, mail_triaged, cfg, today="2026-12-22", sources_checked=checked)

            srv = start_wishlist_server(prio, host="127.0.0.1", port=0, sync_docker=False, sources_path=srcs, state_path=state_f)
            port = srv.server_address[1]
            csrf = srv.csrf_token  # type: ignore[attr-defined]
            post_headers = {"Content-Type": "application/json", "X-Pierre-CSRF": csrf}
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                html_body = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
                self.assertIn("COMMAND DECK", html_body)
                self.assertIn("Discovery Sources", html_body)
                self.assertIn("Entry History", html_body)
                self.assertIn("snow-canvas", html_body)
                self.assertIn(csrf, html_body)

                # Verify CSRF & Content-Type & SSRF protections!
                req_bad_ct = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/demo/reset",
                    data=b"{}",
                    headers={"Content-Type": "text/plain"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ct_ctx:
                    urllib.request.urlopen(req_bad_ct)
                self.assertEqual(ct_ctx.exception.code, 415)

                req_no_csrf = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/demo/reset",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as csrf_ctx:
                    urllib.request.urlopen(req_no_csrf)
                self.assertEqual(csrf_ctx.exception.code, 403)

                req_ssrf = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/sources/test",
                    data=json.dumps({"url": "http://169.254.169.254/latest/meta-data/", "format": "auto"}).encode("utf-8"),
                    headers=post_headers,
                    method="POST",
                )
                ssrf_res = json.loads(urllib.request.urlopen(req_ssrf).read().decode("utf-8"))
                self.assertFalse(ssrf_res["ok"])
                self.assertIn("Blocked", ssrf_res["error"])

                st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read().decode("utf-8"))
                self.assertEqual(len(st["priorities"]), 5)
                self.assertEqual(len(st["available_items"]), 4)
                self.assertEqual(len(st["pending_confirmations"]), 1)
                self.assertEqual(len(st["verify_winners"]), 1)

                # Test Feed endpoint against local mock feeds
                req_test = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/sources/test",
                    data=json.dumps({"url": self.feeds_url, "format": "auto"}).encode("utf-8"),
                    headers=post_headers,
                    method="POST",
                )
                tested = json.loads(urllib.request.urlopen(req_test).read().decode("utf-8"))
                self.assertTrue(tested["ok"])
                self.assertEqual(tested["detected_format"], "json")
                self.assertEqual(tested["item_count"], 6)

                # Confirm manual sign-up + log did_not_win outcome -> Entry History ledger!
                req_conf = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "confirm", "item_id": "msg_011_manual_signup_confirm"}).encode("utf-8"),
                    headers=post_headers,
                    method="POST",
                )
                res_conf = json.loads(urllib.request.urlopen(req_conf).read().decode("utf-8"))
                self.assertEqual(len(res_conf["state"]["entered_items"]), 1)
                self.assertEqual(len(res_conf["state"]["pending_confirmations"]), 0)

                req_lost = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "did_not_win", "item_id": "feed_004_ironwolf_nas_raffle"}).encode("utf-8"),
                    headers=post_headers,
                    method="POST",
                )
                res_lost = json.loads(urllib.request.urlopen(req_lost).read().decode("utf-8"))
                self.assertEqual(len(res_lost["state"]["outcome_history"]), 1)
                self.assertEqual(res_lost["state"]["outcome_history"][0]["status"], "DID NOT WIN")

                req_won = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "won", "item_id": "msg_004_possible_winner_verify"}).encode("utf-8"),
                    headers=post_headers,
                    method="POST",
                )
                res_won = json.loads(urllib.request.urlopen(req_won).read().decode("utf-8"))
                self.assertEqual(len(res_won["state"]["verify_winners"]), 0)
                self.assertEqual(res_won["state"]["outcome_history"][0]["status"], "WON")

                # Reorder priorities via /api/priorities
                reordered = [st["priorities"][1], st["priorities"][0]] + st["priorities"][2:]
                req_p = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/priorities",
                    data=json.dumps({"priorities": reordered}).encode("utf-8"),
                    headers=post_headers,
                    method="POST",
                )
                saved = json.loads(urllib.request.urlopen(req_p).read().decode("utf-8"))
                self.assertEqual(saved["status"], "saved")
                self.assertIn("Graphics Cards", saved["priorities"][0]["name"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_live_gmail_html_rfc2822_dates_noise_filter_and_safe_merge(self) -> None:
        import base64
        from mailroom.gmail_client import MailMessage, _extract_body
        from mailroom.wishlist_ui import _merge_sandbox_into_host

        html_payload = {
            "mimeType": "text/html",
            "body": {
                "data": base64.urlsafe_b64encode(
                    b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">'
                    b'<html><body><img src="https://tracker.example/pixel.png" />'
                    b'<p>Win an RTX 5090 Holiday Giveaway! Ends Dec 28, 2026.</p>'
                    b'<a href="https://example.com/rtx-giveaway">Enter Now</a>'
                    b'<a href="https://example.com/unsubscribe">Unsubscribe</a></body></html>'
                ).decode("ascii")
            },
        }
        cleaned = _extract_body(html_payload)
        self.assertNotIn("<!DOCTYPE", cleaned)
        self.assertIn("https://example.com/rtx-giveaway", cleaned)

        cfg = parse_priorities_yaml(REPO_ROOT / "config" / "priorities.yaml")
        msgs = [
            MailMessage(
                id="live_html_1",
                subject="RTX 5090 Holiday Giveaway",
                sender="deals@example.com",
                date="Tue, 22 Dec 2026 14:30:00 -0500",
                snippet="",
                body=cleaned,
                labels=["INBOX"],
            ),
            MailMessage(
                id="live_alert_2",
                subject="Google Security Alert: New sign-in on Linux",
                sender="no-reply@accounts.google.com",
                date="Tue, 22 Dec 2026 15:00:00 -0500",
                snippet="We noticed a new sign-in.",
                body="We noticed a new sign-in to your Google Account on a Linux device.",
                labels=["INBOX"],
            ),
        ]
        triaged = {t.message.id: t for t in triage_messages(msgs, cfg)}
        self.assertEqual(triaged["live_html_1"].classification, "legit")
        self.assertEqual(triaged["live_html_1"].deadline, "2026-12-28")
        self.assertEqual(triaged["live_html_1"].url, "https://example.com/rtx-giveaway")
        self.assertEqual(triaged["live_alert_2"].classification, "fluff")

        # Verify host-vs-sandbox merge never drops active host entries AND never resurrects expired/dismissed ones
        host_state = {
            "entered": {
                "https://example.com/1": {"id": "e1", "title": "Saved Entry", "deadline": "2099-12-31"},
                "https://example.com/expired": {"id": "e_old", "title": "Expired Entry", "deadline": "2020-01-01"},
            },
            "dismissed": ["bad_1"],
            "outcome_history": [{"id": "w1", "status": "WON", "title": "Winner"}],
            "updated_at": "2026-12-23T01:00:00.000+00:00",
        }
        fresh_sandbox_state = {
            "initialized": True,
            "tracked": {"bad_1": {"id": "bad_1"}, "https://example.com/1": {"id": "e1"}, "new_2": {"id": "new_2"}},
            "entered": {},
            "dismissed": [],
            "expired_history": [{"id": "e_old", "title": "Expired Entry"}],
            "outcome_history": [],
            "updated_at": "2026-12-23T02:00:00.000+00:00",
        }
        merged = _merge_sandbox_into_host(host_state, fresh_sandbox_state)
        self.assertIn("https://example.com/1", merged["entered"])
        self.assertNotIn("https://example.com/expired", merged["entered"])
        self.assertNotIn("bad_1", merged["tracked"])
        self.assertNotIn("https://example.com/1", merged["tracked"])
        self.assertIn("new_2", merged["tracked"])
        self.assertEqual(len(merged["outcome_history"]), 1)


if __name__ == "__main__":
    unittest.main()
