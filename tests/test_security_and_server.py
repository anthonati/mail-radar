import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from mail_radar.analyzers import analyze_unanalyzed_emails, compute_unsubscribe_candidates
from mail_radar.config import Config, sanitize_http_url
from mail_radar.db import Database, EmailRecord
from mail_radar.demo import seed_demo_emails
from mail_radar.demo_site import build_single_file_demo_html, build_static_demo_site
from mail_radar.llm import (
    BatchEmailInput,
    GeminiAPIExtractor,
    HeuristicExtractor,
    OllamaExtractor,
    OpenAIAPIExtractor,
)
from mail_radar.report import render_html_report
from mail_radar.server import create_server


class TestSecurityAndProductization(unittest.TestCase):
    def test_sanitize_http_url_blocks_unsafe_schemes(self) -> None:
        self.assertEqual(sanitize_http_url("https://example.com/unsub?a=1"), "https://example.com/unsub?a=1")
        self.assertEqual(sanitize_http_url("http://127.0.0.1:11434/api"), "http://127.0.0.1:11434/api")
        self.assertEqual(sanitize_http_url("javascript:alert(1)"), "")
        self.assertEqual(sanitize_http_url("JAVASCRIPT:alert(1)"), "")
        self.assertEqual(sanitize_http_url("data:text/html,<script>alert(1)</script>"), "")
        self.assertEqual(sanitize_http_url("file:///etc/passwd"), "")
        self.assertEqual(sanitize_http_url("https://example.com/\r\nX-Injected: 1"), "")

    def test_malicious_unsubscribe_header_cannot_inject_javascript_href(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=tmp, min_unsub_messages=2)
            with Database(cfg.db_path) as db:
                for i in range(3):
                    db.upsert_email(
                        EmailRecord(
                            id=f"xss_{i}",
                            thread_id=f"t_{i}",
                            date_iso="2026-12-10T10:00:00+00:00",
                            received_ts=1796896800,
                            from_name="<script>alert(1)</script>",
                            from_email="news@verified.example",
                            from_domain="verified.example",
                            subject="<b>Promo</b>",
                            snippet="Sale",
                            body_text="Sale",
                            labels=["INBOX", "UNREAD", "CATEGORY_PROMOTIONS"],
                            is_unread=True,
                            list_unsubscribe="<javascript:alert(1)>",
                            auth_spf="pass",
                            auth_dkim="pass",
                            auth_dmarc="pass",
                            gmail_url="javascript:alert(2)",
                        )
                    )
                unsub = compute_unsubscribe_candidates(db, cfg)
                html_out = render_html_report(db, cfg, unsub)
                self.assertNotIn("javascript:alert", html_out)
                self.assertNotIn("<script>alert(1)</script>", html_out)

    def test_server_refuses_non_loopback_bind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=tmp)
            with self.assertRaises(ValueError):
                create_server(cfg, host="0.0.0.0", port=0)

    def test_local_server_security_headers_csrf_and_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=tmp, llm_backend="heuristic")
            with Database(cfg.db_path) as db:
                seed_demo_emails(db)
                analyze_unanalyzed_emails(db, cfg, HeuristicExtractor())

            server = create_server(cfg, host="127.0.0.1", port=0)
            port = server.server_port
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"

                # 1) Index page has strict CSP without unsafe-inline
                with urllib.request.urlopen(f"{base}/") as resp:
                    self.assertEqual(resp.status, 200)
                    csp = resp.headers.get("Content-Security-Policy", "")
                    self.assertIn("script-src 'self'", csp)
                    self.assertNotIn("unsafe-inline", csp)
                    self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

                # 2) DNS rebinding Host header is rejected with 403
                bad_host_req = urllib.request.Request(
                    f"{base}/api/state", headers={"Host": "evil.example.com"}
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_host_req)
                self.assertEqual(ctx.exception.code, 403)

                # 3) Fetch state + CSRF token
                with urllib.request.urlopen(f"{base}/api/state") as resp:
                    state_data = json.loads(resp.read().decode("utf-8"))
                csrf = state_data["csrf_token"]
                self.assertTrue(len(csrf) >= 20)
                first_item_id = state_data["payload"]["action_items"][0]["id"]
                first_alert_id = state_data["payload"]["price_alerts"][0]["id"]

                # 4) POST without CSRF token is rejected with 403
                no_csrf = urllib.request.Request(
                    f"{base}/api/items/{first_item_id}/status",
                    data=json.dumps({"status": "done"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(no_csrf)
                self.assertEqual(ctx.exception.code, 403)

                # 5) POST with valid CSRF token updates item, alert, and allowlist
                ok_item = urllib.request.Request(
                    f"{base}/api/items/{first_item_id}/status",
                    data=json.dumps({"status": "done"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    method="POST",
                )
                with urllib.request.urlopen(ok_item) as resp:
                    self.assertEqual(resp.status, 200)

                ok_alert = urllib.request.Request(
                    f"{base}/api/alerts/{first_alert_id}/status",
                    data=json.dumps({"status": "acknowledged"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    method="POST",
                )
                with urllib.request.urlopen(ok_alert) as resp:
                    self.assertEqual(resp.status, 200)

                ok_allow = urllib.request.Request(
                    f"{base}/api/allowlist",
                    data=json.dumps({"action": "add", "pattern": "dailydealdigest.example"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    method="POST",
                )
                with urllib.request.urlopen(ok_allow) as resp:
                    self.assertEqual(resp.status, 200)

                # Verify persistence in SQLite
                with urllib.request.urlopen(f"{base}/api/state") as resp:
                    after = json.loads(resp.read().decode("utf-8"))["payload"]
                item_after = next(a for a in after["action_items"] if a["id"] == first_item_id)
                self.assertEqual(item_after["status"], "done")
                alert_after = next(a for a in after["price_alerts"] if a["id"] == first_alert_id)
                self.assertEqual(alert_after["status"], "acknowledged")
                self.assertIn("dailydealdigest.example", {a["pattern"] for a in after["allowlist"]})
            finally:
                server.shutdown()
                server.server_close()

    def test_byo_http_extractors_ollama_gemini_openai(self) -> None:
        sample = [
            BatchEmailInput(
                email_id="e1",
                date_iso="2026-12-14T00:00:00+00:00",
                from_name="Vendor",
                from_email="billing@vendor.example",
                subject="Renewal",
                body_redacted="Renews soon",
            )
        ]
        result_json = json.dumps(
            {"results": [{"email_id": "e1", "action_item": None, "charge": None, "price_alert": None}]}
        )

        # Ollama
        with patch("mail_radar.llm._post_json", return_value={"message": {"content": result_json}}) as m:
            out = OllamaExtractor(model="qwen2.5:7b").extract_batch(sample)
            self.assertEqual(len(out), 1)
            self.assertTrue(m.call_args[0][0].endswith("/api/chat"))

        # Gemini API uses x-goog-api-key header (never key in URL query string)
        gemini_resp = {"candidates": [{"content": {"parts": [{"text": result_json}]}}]}
        with patch("mail_radar.llm._post_json", return_value=gemini_resp) as m:
            out = GeminiAPIExtractor(api_key="test-secret-key").extract_batch(sample)
            self.assertEqual(len(out), 1)
            called_url, _payload, called_headers = m.call_args[0]
            self.assertNotIn("test-secret-key", called_url)
            self.assertEqual(called_headers.get("x-goog-api-key"), "test-secret-key")

        # OpenAI-compatible API
        oai_resp = {"choices": [{"message": {"content": result_json}}]}
        with patch("mail_radar.llm._post_json", return_value=oai_resp) as m:
            out = OpenAIAPIExtractor(api_key="sk-test").extract_batch(sample)
            self.assertEqual(len(out), 1)
            called_url, _payload, called_headers = m.call_args[0]
            self.assertTrue(called_url.endswith("/chat/completions"))
            self.assertEqual(called_headers.get("Authorization"), "Bearer sk-test")

    def test_static_demo_site_build_and_single_file_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "demo-site"
            idx = build_static_demo_site(out_dir, backend="heuristic")
            self.assertTrue(idx.exists())
            for fname in ("index.html", "styles.css", "app.js", "demo-data.json", "vercel.json"):
                self.assertTrue((out_dir / fname).exists(), f"Missing {fname}")

            vercel = json.loads((out_dir / "vercel.json").read_text(encoding="utf-8"))
            csp = next(
                h["value"]
                for h in vercel["headers"][0]["headers"]
                if h["key"] == "Content-Security-Policy"
            )
            self.assertIn("script-src 'self'", csp)
            self.assertNotIn("unsafe-inline", csp)

            single = build_single_file_demo_html(Path(tmp) / "preview.html", backend="heuristic")
            self.assertTrue(single.exists())
            self.assertIn("embedded-radar-data", single.read_text(encoding="utf-8"))

    def test_repo_has_no_personal_paths_or_agentkit_refs(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        forbidden = ("/Users/", "agentkit", "TELEGRAM_BOT_TOKEN=", "BEGIN PRIVATE KEY")
        for path in repo_root.rglob("*"):
            if not path.is_file():
                continue
            if any(part in (".git", "__pycache__", ".venv", "node_modules") for part in path.parts):
                continue
            if path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for needle in forbidden:
                self.assertNotIn(needle, text, f"Forbidden string {needle!r} found in {path}")


if __name__ == "__main__":
    unittest.main()
