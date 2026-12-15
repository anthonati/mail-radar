import base64
import unittest

from mail_radar.db import Database
from mail_radar.gmail import parse_gmail_message


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


class TestGmailAndDB(unittest.TestCase):
    def test_parse_html_gmail_message_and_headers(self) -> None:
        raw = {
            "id": "msg_abc123",
            "threadId": "thr_1",
            "internalDate": "1765756800000",
            "labelIds": ["INBOX", "UNREAD"],
            "snippet": "Your renewal notice",
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [
                    {"name": "From", "value": "DMV Notices <notices@dmv.ca.gov>"},
                    {"name": "Subject", "value": "Registration Renewal"},
                    {"name": "List-Unsubscribe", "value": "<https://dmv.ca.gov/unsub>"},
                    {"name": "List-Unsubscribe-Post", "value": "List-Unsubscribe=One-Click"},
                    {
                        "name": "Authentication-Results",
                        "value": "mx.google.com; dkim=pass header.i=@dmv.ca.gov; spf=pass; dmarc=pass",
                    },
                ],
                "parts": [
                    {
                        "mimeType": "text/html",
                        "body": {
                            "data": _b64(
                                "<html><head><style>body{color:red}</style></head>"
                                "<body><script>alert(1)</script><p>Renew by <b>2027-01-15</b>.</p></body></html>"
                            )
                        },
                    }
                ],
            },
        }
        rec = parse_gmail_message(raw)
        self.assertEqual(rec.id, "msg_abc123")
        self.assertEqual(rec.from_email, "notices@dmv.ca.gov")
        self.assertEqual(rec.from_domain, "dmv.ca.gov")
        self.assertTrue(rec.is_unread)
        self.assertEqual(rec.auth_spf, "pass")
        self.assertEqual(rec.auth_dkim, "pass")
        self.assertEqual(rec.auth_dmarc, "pass")
        self.assertIn("Renew by 2027-01-15.", rec.body_text)
        self.assertNotIn("alert(1)", rec.body_text)
        self.assertNotIn("color:red", rec.body_text)

    def test_action_item_dedup_and_lifecycle(self) -> None:
        with Database(":memory:") as db:
            id1 = db.upsert_action_item(
                title="DMV Renewal Notice",
                vendor="California DMV",
                category="government",
                due_date="2027-01-15",
                urgency="medium",
                action_summary="Renew vehicle tag.",
                source_email_id="m1",
                source_gmail_url="https://mail.google.com/mail/u/0/#all/m1",
            )
            id2 = db.upsert_action_item(
                title="Reminder: DMV Renewal",
                vendor="California DMV",
                category="government",
                due_date="2027-01-15",
                urgency="high",
                action_summary="Final reminder to renew vehicle tag.",
                source_email_id="m2",
                source_gmail_url="https://mail.google.com/mail/u/0/#all/m2",
            )
            self.assertEqual(id1, id2)
            items = db.list_action_items(("open",))
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["urgency"], "high")
            self.assertEqual(items[0]["source_email_id"], "m2")

            self.assertTrue(db.set_action_item_status(id1, "done"))
            self.assertEqual(len(db.list_action_items(("open",))), 0)


if __name__ == "__main__":
    unittest.main()
