import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mail_radar.analyzers import analyze_unanalyzed_emails, compute_unsubscribe_candidates
from mail_radar.config import Config
from mail_radar.db import Database
from mail_radar.demo import seed_demo_emails
from mail_radar.llm import BatchEmailInput, ClaudeCLIExtractor, HeuristicExtractor, _extract_json_payload
from mail_radar.report import write_html_report
from mail_radar.schedule import render_plist_xml
from mail_radar.telegram import format_telegram_digest


class TestAnalyzersReportAndLLM(unittest.TestCase):
    def test_end_to_end_demo_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=tmp, llm_backend="heuristic")
            with Database(cfg.db_path) as db:
                seeded = seed_demo_emails(db)
                self.assertGreaterEqual(seeded, 15)

                summary = analyze_unanalyzed_emails(db, cfg, HeuristicExtractor())
                self.assertEqual(summary.errors, [])
                self.assertGreater(summary.skipped_prefilter, 0)
                self.assertGreater(summary.candidates_sent_to_llm, 0)
                self.assertGreaterEqual(summary.historical_hikes_found, 1)

                # DMV reminders should dedupe into a single government action item
                actions = [dict(r) for r in db.list_action_items(("open",))]
                dmv_items = [a for a in actions if "dmv" in a["vendor"].lower()]
                self.assertEqual(len(dmv_items), 1)

                # Pet insurance notice + silent StreamFlix historical hike should both alert without duplicates
                alerts = [dict(r) for r in db.list_price_alerts(("open",))]
                alert_types = {(a["vendor"].lower(), a["alert_type"]) for a in alerts}
                self.assertTrue(
                    any("trupanion" in v and t == "price_hike_notice" for v, t in alert_types),
                    f"Missing Trupanion hike alert in {alert_types}",
                )
                self.assertTrue(
                    any("streamflix" in v and t == "historical_price_hike" for v, t in alert_types),
                    f"Missing StreamFlix historical hike in {alert_types}",
                )
                trupanion_alerts = [a for a in alerts if "trupanion" in a["vendor"].lower()]
                self.assertEqual(len(trupanion_alerts), 1)

                # Unsubscribe candidates: safe 1-click newsletter vs block/spam sketchy sender
                unsub = compute_unsubscribe_candidates(db, cfg)
                by_domain = {c.sender_domain: c for c in unsub}
                self.assertIn("dailydealdigest.example", by_domain)
                self.assertEqual(by_domain["dailydealdigest.example"].action, "safe_unsubscribe")
                self.assertTrue(by_domain["dailydealdigest.example"].one_click)

                self.assertIn("sketchy-offers.biz", by_domain)
                self.assertEqual(by_domain["sketchy-offers.biz"].action, "block_or_spam")
                self.assertEqual(by_domain["sketchy-offers.biz"].unsubscribe_target, "")

                # Allowlisting removes a sender from cleanup candidates
                db.add_allowlist("dailydealdigest.example", "testing")
                unsub_after = compute_unsubscribe_candidates(db, cfg)
                self.assertNotIn("dailydealdigest.example", {c.sender_domain for c in unsub_after})

                # HTML report + Telegram digest rendering
                report_path = write_html_report(db, cfg, unsub)
                self.assertTrue(report_path.exists())
                html_text = report_path.read_text(encoding="utf-8")
                self.assertIn("mail-radar Weekly Report", html_text)
                self.assertIn("Trupanion", html_text)
                self.assertIn("StreamFlix", html_text)
                self.assertIn("Do NOT click unsubscribe", html_text)

                tg = format_telegram_digest(db, unsub, report_path=report_path)
                self.assertIn("<b>mail-radar Weekly Digest</b>", tg)
                self.assertIn("Trupanion", tg)
                self.assertIn("StreamFlix", tg)

    def test_claude_cli_extractor_uses_safe_flags_and_parses_structured_output(self) -> None:
        fake_stdout = '{"type":"result","structured_output":{"results":[{"email_id":"e1","action_item":null,"charge":null,"price_alert":null}]}}'

        class DummyProc:
            returncode = 0
            stdout = fake_stdout
            stderr = ""

        captured_cmd: list[str] = []

        def fake_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return DummyProc()

        ext = ClaudeCLIExtractor(model="haiku", timeout=30)
        with patch("mail_radar.llm.subprocess.run", side_effect=fake_run):
            out = ext.extract_batch(
                [
                    BatchEmailInput(
                        email_id="e1",
                        date_iso="2026-12-14T10:00:00+00:00",
                        from_name="Test",
                        from_email="test@example.com",
                        subject="Notice",
                        body_redacted="Hello",
                    )
                ]
            )
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["email_id"], "e1")
        self.assertIn("--tools", captured_cmd)
        idx = captured_cmd.index("--tools")
        self.assertEqual(captured_cmd[idx + 1], "")
        self.assertIn("--no-session-persistence", captured_cmd)

    def test_extract_json_payload_variants(self) -> None:
        p1 = _extract_json_payload('{"structured_output": {"results": []}}')
        self.assertEqual(p1, {"results": []})
        p2 = _extract_json_payload('{"result": "```json\\n{\\"results\\": []}\\n```"}')
        self.assertEqual(p2, {"results": []})

    def test_schedule_plist_is_valid_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=tmp, schedule_weekday=0, schedule_hour=9)
            xml_str = render_plist_xml(cfg, send_telegram=True)
            parsed = plistlib.loads(xml_str.encode("utf-8"))
            self.assertEqual(parsed["StartCalendarInterval"]["Weekday"], 0)
            self.assertEqual(parsed["StartCalendarInterval"]["Hour"], 9)
            self.assertIn("--send-telegram", parsed["ProgramArguments"])


if __name__ == "__main__":
    unittest.main()
