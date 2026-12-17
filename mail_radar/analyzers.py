"""Core analysis pipelines: Deadlines, Price Hikes & Renewals, and Unsubscribe/Spam scoring."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from mail_radar.config import Config, sanitize_http_url
from mail_radar.db import Database, normalize_key
from mail_radar.llm import BatchEmailInput, Extractor
from mail_radar.redact import classify_prefilter, redact_sensitive_text


@dataclass
class AnalysisSummary:
    emails_reviewed: int
    candidates_sent_to_llm: int
    skipped_prefilter: int
    action_items_upserted: int
    charges_recorded: int
    price_alerts_upserted: int
    historical_hikes_found: int
    errors: list[str]


@dataclass
class UnsubscribeCandidate:
    sender_email: str
    sender_domain: str
    sender_name: str
    total_count: int
    unread_count: int
    unread_ratio: float
    action: str  # safe_unsubscribe | block_or_spam | filter_archive
    one_click: bool
    unsubscribe_target: str
    auth_trusted: bool
    in_spam: bool
    sample_subject: str
    sample_gmail_url: str
    score: float


def _dollars_to_cents(val: Any) -> int | None:
    if val is None:
        return None
    try:
        f = float(val)
        if f <= 0:
            return None
        return int(round(f * 100))
    except (TypeError, ValueError):
        return None


def _extract_unsub_target(header: str) -> str:
    if not header:
        return ""
    for raw_url in re.findall(r"<(https?://[^>]+)>", header, flags=re.I):
        safe = sanitize_http_url(raw_url)
        if safe:
            return safe
    mailtos = re.findall(r"<(mailto:[^>]+)>", header, flags=re.I)
    if mailtos:
        return mailtos[0].strip()[:200]
    return ""


def _normalize_iso_date(val: Any) -> str | None:
    if not val or not isinstance(val, str):
        return None
    m = re.match(r"^\s*(\d{4}-\d{2}-\d{2})", val)
    return m.group(1) if m else None


def analyze_unanalyzed_emails(
    db: Database,
    cfg: Config,
    extractor: Extractor,
    *,
    limit: int = 500,
) -> AnalysisSummary:
    rows = db.get_unanalyzed_emails(limit=limit)
    bucket_map: dict[str, str] = {}
    candidates: list[dict[str, Any]] = []
    skipped_ids: list[str] = []

    for row in rows:
        email_dict = dict(row)
        bucket = classify_prefilter(email_dict)
        bucket_map[email_dict["id"]] = bucket
        if bucket == "candidate":
            candidates.append(email_dict)
        else:
            skipped_ids.append(email_dict["id"])

    if skipped_ids:
        db.mark_emails_analyzed(skipped_ids, bucket_map)

    action_items_upserted = 0
    charges_recorded = 0
    price_alerts_upserted = 0
    errors: list[str] = []
    email_lookup = {c["id"]: c for c in candidates}

    batch_size = max(1, cfg.llm_batch_size)
    for start in range(0, len(candidates), batch_size):
        chunk = candidates[start : start + batch_size]
        batch_inputs = [
            BatchEmailInput(
                email_id=c["id"],
                date_iso=c["date_iso"],
                from_name=c["from_name"],
                from_email=c["from_email"],
                subject=c["subject"],
                body_redacted=redact_sensitive_text(c["body_text"] or c["snippet"]),
            )
            for c in chunk
        ]
        try:
            extracted_items = extractor.extract_batch(batch_inputs)
        except Exception as exc:
            errors.append(f"Batch {start // batch_size + 1} failed: {exc}")
            continue

        for entry in extracted_items:
            eid = str(entry.get("email_id") or "")
            src = email_lookup.get(eid)
            if not src:
                continue
            gmail_url = src["gmail_url"]

            # 1) Action item
            ai = entry.get("action_item")
            if isinstance(ai, dict) and ai.get("title"):
                db.upsert_action_item(
                    title=str(ai["title"]).strip()[:140],
                    vendor=str(ai.get("vendor") or src["from_name"] or src["from_domain"]).strip()[:80],
                    category=str(ai.get("category") or "other"),
                    due_date=_normalize_iso_date(ai.get("due_date")),
                    urgency=str(ai.get("urgency") or "medium"),
                    action_summary=str(ai.get("action_summary") or "").strip()[:300],
                    source_email_id=eid,
                    source_gmail_url=gmail_url,
                )
                action_items_upserted += 1

            # 2) Charge / subscription ledger entry
            ch = entry.get("charge")
            if isinstance(ch, dict) and ch.get("vendor"):
                amt_cents = _dollars_to_cents(ch.get("amount_usd"))
                if amt_cents:
                    prev_cents = _dollars_to_cents(ch.get("previous_amount_usd"))
                    cdate = _normalize_iso_date(ch.get("charge_date")) or src["date_iso"][:10]
                    rdate = _normalize_iso_date(ch.get("renewal_date"))
                    db.insert_charge(
                        email_id=eid,
                        vendor=str(ch["vendor"]).strip()[:80],
                        plan_name=str(ch.get("plan_name") or "").strip()[:80],
                        amount_cents=amt_cents,
                        currency=str(ch.get("currency") or "USD").upper()[:8],
                        cadence=str(ch.get("cadence") or "unknown"),
                        charge_date=cdate,
                        is_renewal_notice=bool(ch.get("is_renewal_notice")),
                        renewal_date=rdate,
                        previous_amount_cents=prev_cents,
                        notes=str(ch.get("notes") or "").strip()[:200],
                    )
                    charges_recorded += 1

            # 3) Explicit price hike / renewal / term change alert
            pa = entry.get("price_alert")
            if isinstance(pa, dict) and pa.get("vendor"):
                old_c = _dollars_to_cents(pa.get("old_amount_usd"))
                new_c = _dollars_to_cents(pa.get("new_amount_usd"))
                pct: float | None = None
                if old_c and new_c and old_c > 0:
                    pct = round(((new_c - old_c) / old_c) * 100.0, 1)
                eff = _normalize_iso_date(pa.get("effective_date"))
                alert_type = str(pa.get("alert_type") or "price_hike_notice")
                vendor = str(pa["vendor"]).strip()[:80]
                dedup_key = f"{normalize_key(vendor)}|{alert_type}|{(eff or src['date_iso'][:7])[:7]}"
                db.upsert_price_alert(
                    dedup_key=dedup_key,
                    vendor=vendor,
                    plan_name=str(pa.get("plan_name") or "").strip()[:80],
                    alert_type=alert_type,
                    old_amount_cents=old_c,
                    new_amount_cents=new_c,
                    currency=str(pa.get("currency") or "USD").upper()[:8],
                    pct_change=pct,
                    effective_date=eff,
                    summary=str(pa.get("summary") or src["subject"]).strip()[:240],
                    source_email_id=eid,
                    source_gmail_url=gmail_url,
                )
                price_alerts_upserted += 1

        db.mark_emails_analyzed([c["id"] for c in chunk], bucket_map)

    historical_hikes = detect_historical_price_hikes(db, cfg)
    return AnalysisSummary(
        emails_reviewed=len(rows),
        candidates_sent_to_llm=len(candidates),
        skipped_prefilter=len(skipped_ids),
        action_items_upserted=action_items_upserted,
        charges_recorded=charges_recorded,
        price_alerts_upserted=price_alerts_upserted,
        historical_hikes_found=historical_hikes,
        errors=errors,
    )


def detect_historical_price_hikes(db: Database, cfg: Config) -> int:
    """Compare recurring charges per vendor over time to catch unannounced price hikes."""
    rows = db.list_charges()
    existing_alerts = [
        (normalize_key(r["vendor"]), r["alert_type"], (r["effective_date"] or "")[:7])
        for r in db.list_price_alerts(("open", "acknowledged", "dismissed"))
    ]
    existing_hikes = {(v, m) for v, t, m in existing_alerts if "hike" in t}
    existing_any = {(v, m) for v, _, m in existing_alerts}

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        d = dict(row)
        if d["cadence"] == "one_time":
            continue
        grouped[(d["vendor_key"], d["cadence"])].append(d)

    found = 0
    for (vendor_key, cadence), history in grouped.items():
        # Sort by charge_date ascending; collapse duplicate same-month records keeping latest
        history.sort(key=lambda r: (r["charge_date"], r["id"]))
        if len(history) < 2:
            continue
        latest = history[-1]
        prior_candidates = [h for h in history[:-1] if h["charge_date"] < latest["charge_date"]]
        if not prior_candidates:
            continue
        prev = prior_candidates[-1]
        old_c = int(prev["amount_cents"])
        new_c = int(latest["amount_cents"])
        if new_c <= old_c or old_c <= 0:
            continue
        diff_c = new_c - old_c
        pct = round((diff_c / old_c) * 100.0, 1)
        if diff_c < cfg.price_hike_min_cents or pct < cfg.price_hike_min_pct:
            continue

        ym = latest["charge_date"][:7]
        if (vendor_key, ym) in existing_hikes:
            continue

        dedup_key = f"{vendor_key}|historical_price_hike|{ym}"
        cadence_label = f" ({cadence})" if cadence != "unknown" else ""
        summary = (
            f"{latest['vendor']}{cadence_label} increased from "
            f"${old_c / 100:.2f} ({prev['charge_date']}) to "
            f"${new_c / 100:.2f} ({latest['charge_date']}) (+{pct:.1f}%)."
        )
        db.upsert_price_alert(
            dedup_key=dedup_key,
            vendor=latest["vendor"],
            plan_name=latest["plan_name"] or prev["plan_name"],
            alert_type="historical_price_hike",
            old_amount_cents=old_c,
            new_amount_cents=new_c,
            currency=latest["currency"] or "USD",
            pct_change=pct,
            effective_date=latest["charge_date"],
            summary=summary,
            source_email_id=latest["email_id"],
            source_gmail_url=latest.get("source_gmail_url") or "",
        )
        existing_hikes.add((vendor_key, ym))
        existing_any.add((vendor_key, ym))
        found += 1

    # Also check for upcoming renewal notices in charges within lookahead window
    today = date.today()
    horizon = today + timedelta(days=cfg.renewal_lookahead_days)
    for row in rows:
        d = dict(row)
        rdate_str = d.get("renewal_date")
        if not rdate_str:
            continue
        try:
            rdate = date.fromisoformat(rdate_str)
        except ValueError:
            continue
        if today <= rdate <= horizon:
            ym = rdate_str[:7]
            if (d["vendor_key"], ym) in existing_any:
                continue
            dedup_key = f"{d['vendor_key']}|upcoming_renewal|{ym}"
            old_c = d.get("previous_amount_cents")
            new_c = d["amount_cents"]
            pct = (
                round(((new_c - old_c) / old_c) * 100.0, 1)
                if old_c and old_c > 0
                else None
            )
            db.upsert_price_alert(
                dedup_key=dedup_key,
                vendor=d["vendor"],
                plan_name=d["plan_name"],
                alert_type="upcoming_renewal",
                old_amount_cents=old_c,
                new_amount_cents=new_c,
                currency=d["currency"] or "USD",
                pct_change=pct,
                effective_date=rdate_str,
                summary=f"{d['vendor']} renews on {rdate_str} at ${new_c / 100:.2f}.",
                source_email_id=d["email_id"],
                source_gmail_url=d.get("source_gmail_url") or "",
            )
            existing_any.add((d["vendor_key"], ym))
    return found


def compute_unsubscribe_candidates(
    db: Database, cfg: Config, *, lookback_days: int = 180, top_n: int = 25
) -> list[UnsubscribeCandidate]:
    """Score noisy senders and separate safe List-Unsubscribe from sketchy spam."""
    allowlist = db.get_allowlist_set()
    cutoff_ts = int((datetime.now(timezone.utc) - timedelta(days=lookback_days)).timestamp())
    rows = db.conn.execute(
        """
        SELECT * FROM emails
        WHERE received_ts >= ?
        ORDER BY received_ts DESC
        """,
        (cutoff_ts,),
    ).fetchall()

    # Keep important senders (those that produced open action items or charges) out of unsub noise
    protected_emails = {
        r["source_email_id"]
        for r in db.conn.execute(
            "SELECT source_email_id FROM action_items UNION SELECT email_id FROM charges"
        ).fetchall()
    }
    protected_senders: set[str] = set()
    by_sender: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for row in rows:
        d = dict(row)
        sender_email = (d["from_email"] or "").lower()
        sender_domain = (d["from_domain"] or "").lower()
        if not sender_email:
            continue
        if d["id"] in protected_emails:
            protected_senders.add(sender_email)
        if sender_email in allowlist or sender_domain in allowlist:
            continue
        by_sender[sender_email].append(d)

    candidates: list[UnsubscribeCandidate] = []
    for sender_email, msgs in by_sender.items():
        if sender_email in protected_senders:
            continue
        total = len(msgs)
        unread = sum(1 for m in msgs if m["is_unread"])
        unread_ratio = unread / total if total else 0.0

        has_unsub = any(bool(m["list_unsubscribe"]) for m in msgs)
        one_click = any(bool(m["list_unsubscribe_post"]) for m in msgs)
        unsub_target = next(
            (_extract_unsub_target(m["list_unsubscribe"]) for m in msgs if m["list_unsubscribe"]),
            "",
        )
        labels_union: set[str] = set()
        for m in msgs:
            try:
                labels_union.update(json.loads(m["labels_json"] or "[]"))
            except ValueError:
                pass
        in_spam = "SPAM" in labels_union
        in_promo = "CATEGORY_PROMOTIONS" in labels_union

        auth_pass_count = sum(
            1
            for m in msgs
            if m["auth_spf"] == "pass" or m["auth_dkim"] == "pass" or m["auth_dmarc"] == "pass"
        )
        auth_fail = any(
            m["auth_spf"] == "fail" or m["auth_dkim"] == "fail" or m["auth_dmarc"] == "fail"
            for m in msgs
        )
        auth_trusted = auth_pass_count > 0 and not auth_fail

        qualifies = (
            in_spam
            or (total >= cfg.min_unsub_messages and unread_ratio >= cfg.min_unsub_unread_ratio)
            or (in_promo and total >= max(2, cfg.min_unsub_messages - 1) and unread_ratio >= 0.8)
        )
        if not qualifies:
            continue

        # Never recommend clicking unsubscribe on spam or unauthenticated senders
        if in_spam or not auth_trusted:
            action = "block_or_spam"
        elif has_unsub:
            action = "safe_unsubscribe"
        else:
            action = "filter_archive"

        newest = msgs[0]
        score = round((unread * (1.0 + unread_ratio)) + (4.0 if in_spam else 0.0), 2)
        candidates.append(
            UnsubscribeCandidate(
                sender_email=sender_email,
                sender_domain=newest["from_domain"],
                sender_name=newest["from_name"] or newest["from_domain"],
                total_count=total,
                unread_count=unread,
                unread_ratio=round(unread_ratio, 2),
                action=action,
                one_click=one_click,
                unsubscribe_target=unsub_target if action == "safe_unsubscribe" else "",
                auth_trusted=auth_trusted,
                in_spam=in_spam,
                sample_subject=newest["subject"],
                sample_gmail_url=newest["gmail_url"],
                score=score,
            )
        )

    candidates.sort(key=lambda c: (-c.score, -c.unread_count, c.sender_email))
    return candidates[:top_n]
