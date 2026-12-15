import unittest

from mail_radar.redact import classify_prefilter, redact_sensitive_text


class TestRedactAndPrefilter(unittest.TestCase):
    def test_redacts_pii_and_secrets(self) -> None:
        raw = (
            "SSN 123-45-6789, Card 4111-1111-1111-4242, "
            "Your verification code is 839201. "
            "Policy # TP-44991822. "
            "Reset: https://example.com/reset?token=supersecret123&ok=1"
        )
        cleaned = redact_sensitive_text(raw)
        self.assertNotIn("123-45-6789", cleaned)
        self.assertIn("[REDACTED_SSN]", cleaned)
        self.assertNotIn("4111-1111-1111-4242", cleaned)
        self.assertIn("****4242", cleaned)
        self.assertNotIn("839201", cleaned)
        self.assertIn("[REDACTED_CODE]", cleaned)
        self.assertNotIn("TP-44991822", cleaned)
        self.assertIn("****1822", cleaned)
        self.assertNotIn("supersecret123", cleaned)
        self.assertIn("token=[REDACTED]", cleaned)

    def test_renewal_with_unsubscribe_header_still_candidate(self) -> None:
        email = {
            "subject": "Your Pet Health Insurance Renewal & New Rate",
            "snippet": "Your monthly rate increases from $64.50 to $88.75",
            "body_text": "Auto-renew policy notice.",
            "labels": ["INBOX", "CATEGORY_PROMOTIONS"],
            "list_unsubscribe": "<https://pet.example/unsub>",
        }
        self.assertEqual(classify_prefilter(email), "candidate")

    def test_pure_promo_skips_llm(self) -> None:
        email = {
            "subject": "50% OFF Flash Sale — Shop Now!",
            "snippet": "Limited-time offer on new arrivals with free shipping.",
            "body_text": "Use coupon code SAVE50 today only.",
            "labels": ["INBOX", "CATEGORY_PROMOTIONS"],
            "list_unsubscribe": "<https://store.example/unsub>",
        }
        self.assertEqual(classify_prefilter(email), "promo")

    def test_casual_personal_mail_skips_llm(self) -> None:
        email = {
            "subject": "Dinner Friday?",
            "snippet": "Hey, want to grab tacos around 7pm?",
            "body_text": "Let me know what works for you!",
            "labels": ["INBOX"],
            "list_unsubscribe": "",
        }
        self.assertEqual(classify_prefilter(email), "skip")


if __name__ == "__main__":
    unittest.main()
