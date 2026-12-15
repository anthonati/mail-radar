"""Telegram weekly digest formatter and sender."""

from __future__ import annotations

import html
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

from mail_radar.analyzers import UnsubscribeCandidate
from mail_radar.config import Config, resolve_telegram_credentials
from mail_radar.db import Database
from mail_radar.report import _days_until, _fmt_money


def format_telegram_digest(
    db: Database,
    unsub_candidates: list[UnsubscribeCandidate],
    *,
    report_path: Path | None = None,
    max_items_per_section: int = 5,
) -> str:
    today_iso = date.today().isoformat()
    actions = [dict(r) for r in db.list_action_items(("open",), include_snoozed_due=today_iso)]
    alerts = [dict(r) for r in db.list_price_alerts(("open",))]

    def esc(val: Any) -> str:
        return html.escape(str(val or ""), quote=False)

    lines = [f"<b>mail-radar Weekly Digest</b> ({today_iso})"]

    # 1) Action Needed Soon
    lines.append(f"\n<b>Action Needed Soon ({len(actions)})</b>")
    if not actions:
        lines.append("• None right now")
    else:
        for it in actions[:max_items_per_section]:
            due = f"{it['due_date']} ({_days_until(it['due_date'])})" if it["due_date"] else "no date"
            urg = "!" if it["urgency"] == "high" else "•"
            lines.append(f"{urg} <b>{esc(it['vendor'])}</b>: {esc(it['title'][:70])} — <i>{esc(due)}</i>")
        if len(actions) > max_items_per_section:
            lines.append(f"  … +{len(actions) - max_items_per_section} more in HTML report")

    # 2) Price Hikes & Renewals
    lines.append(f"\n<b>Price Hikes &amp; Renewals ({len(alerts)})</b>")
    if not alerts:
        lines.append("• None flagged")
    else:
        for al in alerts[:max_items_per_section]:
            if al["old_amount_cents"] and al["new_amount_cents"]:
                price = (
                    f"{_fmt_money(al['old_amount_cents'], al['currency'])} → "
                    f"{_fmt_money(al['new_amount_cents'], al['currency'])}"
                )
                if al["pct_change"]:
                    price += f" (+{al['pct_change']:.1f}%)"
            else:
                price = _fmt_money(al["new_amount_cents"], al["currency"])
            eff = f" on {al['effective_date']}" if al["effective_date"] else ""
            lines.append(f"• <b>{esc(al['vendor'])}</b>: {esc(price)}{esc(eff)}")
        if len(alerts) > max_items_per_section:
            lines.append(f"  … +{len(alerts) - max_items_per_section} more in HTML report")

    # 3) Cleanup / Unsubscribe
    safe_unsub = [c for c in unsub_candidates if c.action == "safe_unsubscribe"]
    block_spam = [c for c in unsub_candidates if c.action == "block_or_spam"]
    lines.append(f"\n<b>Inbox Cleanup ({len(unsub_candidates)})</b>")
    if not unsub_candidates:
        lines.append("• Inbox looks quiet")
    else:
        for c in unsub_candidates[:max_items_per_section]:
            tag = "unsub" if c.action == "safe_unsubscribe" else ("block/spam" if c.action == "block_or_spam" else "filter")
            lines.append(f"• <code>{esc(c.sender_domain)}</code> ({c.unread_count}/{c.total_count} unread · {tag})")
        lines.append(f"  ({len(safe_unsub)} safe unsub, {len(block_spam)} block/spam)")

    if report_path:
        lines.append(f"\nFull report: <code>{esc(str(report_path))}</code>")

    return "\n".join(lines)[:3800]


def send_telegram_digest(
    cfg: Config, html_message: str, *, dry_run: bool = False
) -> dict[str, Any]:
    if dry_run:
        return {"ok": True, "dry_run": True, "preview": html_message}

    token, chat_id = resolve_telegram_credentials(cfg)
    if not token or not chat_id:
        raise RuntimeError(
            "Telegram credentials not found. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID "
            "(or configure them in ~/.mail-radar/config.json or ~/.agentkit/config)."
        )

    base = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org")
    params = {
        "chat_id": chat_id,
        "text": html_message,
        "parse_mode": "HTML",
        "link_preview_options": json.dumps({"is_disabled": True}),
    }
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(f"{base}/bot{token}/sendMessage", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram API error ({exc.code}): {body[:300]}") from exc
