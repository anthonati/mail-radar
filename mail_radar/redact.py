"""PII/secret redaction and zero-cost deterministic email pre-filtering."""

from __future__ import annotations

import json
import re
from typing import Any

# --- Redaction patterns ---

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_OTP_RE = re.compile(
    r"(?i)\b((?:verification|security|one[- ]time|login|auth(?:entication)?|confirmation)?\s*"
    r"(?:code|otp|pin|passcode)\s*(?:is|:|#)?\s*)(\d{4,8})\b"
)
_ACCOUNT_RE = re.compile(
    r"(?i)\b((?:account|routing|policy|member(?:ship)?|card|license)\s*(?:number|num|no\.?|#)\s*[:#]?\s*)"
    r"([A-Z0-9-]{6,20})"
)
_URL_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|access_token|auth|key|apikey|api_key|sig|signature|secret|code|password|reset)=)([^&\s]+)"
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")


def _mask_keep_last4(match: re.Match[str]) -> str:
    prefix, val = match.group(1), match.group(2)
    alnum = re.sub(r"[^A-Za-z0-9]", "", val)
    if len(alnum) <= 4:
        return match.group(0)
    return f"{prefix}****{alnum[-4:]}"


def _mask_card(match: re.Match[str]) -> str:
    raw = match.group(0)
    digits = re.sub(r"\D", "", raw)
    # Avoid masking phone numbers or timestamps unless 13-19 digits
    if not (13 <= len(digits) <= 19):
        return raw
    return f"[REDACTED_CARD_****{digits[-4:]}]"


def redact_sensitive_text(text: str, max_chars: int = 2500) -> str:
    """Scrub SSNs, card numbers, OTP codes, URL tokens, and full account numbers."""
    out = text or ""
    out = _JWT_RE.sub("[REDACTED_JWT]", out)
    out = _URL_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _SSN_RE.sub("[REDACTED_SSN]", out)
    out = _OTP_RE.sub(r"\1[REDACTED_CODE]", out)
    out = _ACCOUNT_RE.sub(_mask_keep_last4, out)
    out = _CARD_RE.sub(_mask_card, out)
    out = re.sub(r"\s{3,}", "  ", out).strip()
    if len(out) > max_chars:
        out = out[:max_chars] + "\n[...truncated...]"
    return out


# --- Deterministic pre-filtering ---

_CANDIDATE_STRONG_RE = re.compile(
    r"(?i)\b("
    r"renew(?:al|ing|ed|s)?|auto[- ]?renew|expir(?:e|es|ed|ing|ation)|"
    r"registration|dmv|vehicle\s+tag|smog\s+check|driver['’]?s?\s+license|passport|"
    r"action\s+required|action\s+needed|response\s+required|due\s+date|past\s+due|overdue|final\s+notice|"
    r"price\s+(?:increase|hike|change|update|adjustment)|"
    r"rate\s+(?:increase|change|adjustment|update)|new\s+rate|new\s+price|updated\s+pricing|"
    r"premium\s+(?:change|increase|renewal)|policy\s+renewal|pet\s+insurance|insurance\s+(?:policy|renewal|bill)|"
    r"billing\s+(?:statement|update|notice)|invoice|receipt|payment\s+(?:due|received|failed|declined)|"
    r"subscription|membership\s+(?:renewal|fee|charge)|monthly\s+(?:charge|bill|plan)|annual\s+(?:plan|fee|renewal)|"
    r"terms\s+of\s+service|fee\s+(?:change|increase|schedule)|domain\s+(?:renewal|expir)|"
    r"tax\s+(?:document|form|due|deadline)|1099|w-2|warranty\s+expir|recall\s+notice"
    r")\b"
)

_DOLLAR_RE = re.compile(r"(?:\$|USD\s*)\d{1,5}(?:,\d{3})*(?:\.\d{2})?")

_PROMO_ONLY_RE = re.compile(
    r"(?i)\b("
    r"%\s*off|flash\s+sale|limited[- ]time\s+offer|shop\s+now|promo\s+code|coupon|"
    r"free\s+shipping|clearance|black\s+friday|cyber\s+monday|weekly\s+deals|"
    r"new\s+arrivals|just\s+dropped|earn\s+points|save\s+up\s+to"
    r")\b"
)


def classify_prefilter(email: dict[str, Any]) -> str:
    """Route email into candidate | promo | skip without spending LLM tokens.

    Important: Deadline, billing, renewal, and price-hike signals take priority
    over List-Unsubscribe / Promotions labels so legitimate renewal notices are
    never silently skipped.
    """
    subject = str(email.get("subject") or "")
    snippet = str(email.get("snippet") or "")
    body = str(email.get("body_text") or "")[:3000]
    combined = f"{subject}\n{snippet}\n{body}"

    raw_labels = email.get("labels_json") or email.get("labels") or []
    if isinstance(raw_labels, str):
        try:
            labels = set(json.loads(raw_labels))
        except ValueError:
            labels = set()
    else:
        labels = set(raw_labels)

    if "SPAM" in labels or "TRASH" in labels:
        return "promo"

    # Strong signals always go to LLM candidate extraction
    if _CANDIDATE_STRONG_RE.search(combined):
        return "candidate"

    has_unsub = bool(email.get("list_unsubscribe") or email.get("list_id"))
    is_promo_label = "CATEGORY_PROMOTIONS" in labels or "CATEGORY_SOCIAL" in labels

    # Clear promotional blast without any strong renewal/deadline/billing terms
    if is_promo_label or (has_unsub and _PROMO_ONLY_RE.search(combined)):
        return "promo"

    # Non-promo email containing a dollar figure may be an informal receipt or bill
    if _DOLLAR_RE.search(f"{subject}\n{snippet}") and not has_unsub:
        return "candidate"

    if has_unsub:
        return "promo"

    return "skip"
