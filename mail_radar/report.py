"""Local HTML report and CLI text summary generation."""

from __future__ import annotations

import html
from datetime import date, datetime
from pathlib import Path
from typing import Any

from mail_radar.analyzers import UnsubscribeCandidate
from mail_radar.config import Config, ensure_private_dir
from mail_radar.db import Database


def _fmt_money(cents: int | None, currency: str = "USD") -> str:
    if cents is None:
        return "—"
    prefix = "$" if currency == "USD" else f"{currency} "
    return f"{prefix}{cents / 100:,.2f}"


def _days_until(iso_date: str | None) -> str:
    if not iso_date:
        return "No date"
    try:
        target = date.fromisoformat(iso_date[:10])
    except ValueError:
        return iso_date
    delta = (target - date.today()).days
    if delta < 0:
        return f"{abs(delta)}d overdue"
    if delta == 0:
        return "Due today"
    if delta == 1:
        return "Tomorrow"
    return f"In {delta}d"


def _summarize_subscriptions(charges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_vendor: dict[str, list[dict[str, Any]]] = {}
    for ch in charges:
        by_vendor.setdefault(ch["vendor_key"], []).append(ch)
    summary: list[dict[str, Any]] = []
    for vendor_key, rows in sorted(by_vendor.items()):
        rows.sort(key=lambda r: (r["charge_date"], r["id"]))
        latest = rows[-1]
        prior = rows[-2] if len(rows) >= 2 else None
        prev_cents = latest.get("previous_amount_cents") or (prior["amount_cents"] if prior else None)
        pct = None
        if prev_cents and prev_cents > 0 and latest["amount_cents"] != prev_cents:
            pct = round(((latest["amount_cents"] - prev_cents) / prev_cents) * 100.0, 1)
        summary.append(
            {
                "vendor": latest["vendor"],
                "plan_name": latest["plan_name"],
                "cadence": latest["cadence"],
                "latest_cents": latest["amount_cents"],
                "prev_cents": prev_cents,
                "pct_change": pct,
                "currency": latest["currency"],
                "last_date": latest["charge_date"],
                "renewal_date": latest.get("renewal_date"),
                "count": len(rows),
                "gmail_url": latest.get("source_gmail_url") or "",
            }
        )
    summary.sort(key=lambda s: (-s["latest_cents"], s["vendor"].lower()))
    return summary


def render_html_report(
    db: Database,
    cfg: Config,
    unsub_candidates: list[UnsubscribeCandidate],
    *,
    generated_at: str | None = None,
) -> str:
    now_str = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    today_iso = date.today().isoformat()
    action_items = [dict(r) for r in db.list_action_items(("open",), include_snoozed_due=today_iso)]
    price_alerts = [dict(r) for r in db.list_price_alerts(("open",))]
    charges = [dict(r) for r in db.list_charges()]
    subs = _summarize_subscriptions(charges)
    total_emails = db.email_count()

    def esc(val: Any) -> str:
        return html.escape(str(val or ""), quote=True)

    # Action items rows
    action_rows_html = []
    for it in action_items:
        urg = it["urgency"]
        badge_cls = "badge-red" if urg == "high" else ("badge-amber" if urg == "medium" else "badge-gray")
        due_text = it["due_date"] or "Unspecified"
        due_rel = _days_until(it["due_date"])
        link = f'<a href="{esc(it["source_gmail_url"])}" target="_blank" rel="noopener">Open in Gmail</a>' if it["source_gmail_url"] else ""
        action_rows_html.append(
            f"""
            <tr>
              <td><span class="badge {badge_cls}">{esc(urg)}</span></td>
              <td><strong>{esc(it["title"])}</strong><div class="sub">{esc(it["vendor"])} · {esc(it["category"])}</div></td>
              <td><strong>{esc(due_text)}</strong><div class="sub">{esc(due_rel)}</div></td>
              <td>{esc(it["action_summary"])}<div class="sub">ID #{it["id"]} · <code>mail-radar items done {it["id"]}</code></div></td>
              <td>{link}</td>
            </tr>"""
        )

    # Price alerts rows
    alert_rows_html = []
    for al in price_alerts:
        atype = al["alert_type"]
        badge_cls = "badge-red" if "hike" in atype else "badge-amber"
        label = atype.replace("_", " ")
        price_str = (
            f'{_fmt_money(al["old_amount_cents"], al["currency"])} &rarr; '
            f'<strong>{_fmt_money(al["new_amount_cents"], al["currency"])}</strong>'
            if al["old_amount_cents"]
            else f'<strong>{_fmt_money(al["new_amount_cents"], al["currency"])}</strong>'
        )
        pct_str = f' <span class="pct">+{al["pct_change"]:.1f}%</span>' if al["pct_change"] and al["pct_change"] > 0 else ""
        link = f'<a href="{esc(al["source_gmail_url"])}" target="_blank" rel="noopener">Open in Gmail</a>' if al["source_gmail_url"] else ""
        alert_rows_html.append(
            f"""
            <tr>
              <td><span class="badge {badge_cls}">{esc(label)}</span></td>
              <td><strong>{esc(al["vendor"])}</strong><div class="sub">{esc(al["plan_name"])}</div></td>
              <td>{price_str}{pct_str}</td>
              <td>{esc(al["effective_date"] or "—")}</td>
              <td>{esc(al["summary"])}<div class="sub">ID #{al["id"]} · <code>mail-radar alerts ack {al["id"]}</code></div></td>
              <td>{link}</td>
            </tr>"""
        )

    # Subscription ledger rows
    sub_rows_html = []
    for s in subs:
        delta = ""
        if s["pct_change"] is not None:
            sign = "+" if s["pct_change"] > 0 else ""
            cls = "pct" if s["pct_change"] > 0 else "sub"
            delta = f' <span class="{cls}">({sign}{s["pct_change"]:.1f}%)</span>'
        sub_rows_html.append(
            f"""
            <tr>
              <td><strong>{esc(s["vendor"])}</strong><div class="sub">{esc(s["plan_name"])}</div></td>
              <td>{esc(s["cadence"])}</td>
              <td><strong>{_fmt_money(s["latest_cents"], s["currency"])}</strong>{delta}</td>
              <td>{_fmt_money(s["prev_cents"], s["currency"])}</td>
              <td>{esc(s["last_date"])}</td>
              <td>{esc(s["renewal_date"] or "—")}</td>
            </tr>"""
        )

    # Unsubscribe / spam rows
    unsub_rows_html = []
    for c in unsub_candidates:
        if c.action == "safe_unsubscribe":
            badge = '<span class="badge badge-green">Safe Unsubscribe' + (" · 1-Click" if c.one_click else "") + "</span>"
            action_cell = (
                f'<a href="{esc(c.unsubscribe_target)}" target="_blank" rel="noopener">Unsubscribe link</a>'
                if c.unsubscribe_target.startswith("http")
                else f"<code>{esc(c.unsubscribe_target or 'Header present')}</code>"
            )
        elif c.action == "block_or_spam":
            badge = '<span class="badge badge-red">Block / Mark Spam</span>'
            action_cell = '<span class="warn">Do NOT click unsubscribe (unverified/spam)</span>'
        else:
            badge = '<span class="badge badge-amber">Filter / Archive</span>'
            action_cell = "Create skip-inbox filter in Gmail"

        gmail_link = f'<a href="{esc(c.sample_gmail_url)}" target="_blank" rel="noopener">Latest</a>' if c.sample_gmail_url else ""
        pct_unread = int(round(c.unread_ratio * 100))
        unsub_rows_html.append(
            f"""
            <tr>
              <td>{badge}</td>
              <td><strong>{esc(c.sender_name)}</strong><div class="sub">{esc(c.sender_email)}</div></td>
              <td><strong>{c.unread_count}/{c.total_count}</strong> unread ({pct_unread}%)</td>
              <td>{esc(c.sample_subject[:90])}</td>
              <td>{action_cell} · {gmail_link}<div class="sub">Keep? <code>mail-radar allowlist add {esc(c.sender_domain)}</code></div></td>
            </tr>"""
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>mail-radar Report ({esc(now_str)})</title>
  <style>
    :root {{
      --bg: #ffffff; --surface: #f7f8fa; --text: #111827; --muted: #6b7280;
      --border: #e5e7eb; --accent: #2563eb;
      --red-bg: #fee2e2; --red-fg: #991b1b;
      --amber-bg: #fef3c7; --amber-fg: #92400e;
      --green-bg: #dcfce7; --green-fg: #166534;
      --gray-bg: #f3f4f6; --gray-fg: #374151;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0f172a; --surface: #1e293b; --text: #f1f5f9; --muted: #94a3b8;
        --border: #334155; --accent: #60a5fa;
        --red-bg: #450a0a; --red-fg: #fca5a5;
        --amber-bg: #451a03; --amber-fg: #fcd34d;
        --green-bg: #052e16; --green-fg: #86efac;
        --gray-bg: #334155; --gray-fg: #cbd5e1;
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg); color: var(--text); margin: 0; padding: 24px; line-height: 1.45;
    }}
    .wrap {{ max-width: 1120px; margin: 0 auto; }}
    header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 24px; }}
    h1 {{ margin: 0; font-size: 1.6rem; }}
    h2 {{ margin: 32px 0 12px; font-size: 1.15rem; }}
    .meta {{ color: var(--muted); font-size: 0.9rem; }}
    .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 24px; }}
    .kpi {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
    .kpi .num {{ font-size: 1.6rem; font-weight: 700; }}
    .kpi .lbl {{ color: var(--muted); font-size: 0.85rem; }}
    .table-wrap {{ overflow-x: auto; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; }}
    th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }}
    tr:last-child td {{ border-bottom: none; }}
    .sub {{ color: var(--muted); font-size: 0.82rem; margin-top: 2px; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.76rem; font-weight: 600; white-space: nowrap; }}
    .badge-red {{ background: var(--red-bg); color: var(--red-fg); }}
    .badge-amber {{ background: var(--amber-bg); color: var(--amber-fg); }}
    .badge-green {{ background: var(--green-bg); color: var(--green-fg); }}
    .badge-gray {{ background: var(--gray-bg); color: var(--gray-fg); }}
    .pct {{ color: var(--red-fg); font-weight: 700; }}
    .warn {{ color: var(--red-fg); font-weight: 600; }}
    a {{ color: var(--accent); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    code {{ font-size: 0.8rem; background: var(--bg); padding: 1px 5px; border-radius: 4px; border: 1px solid var(--border); }}
    .empty {{ padding: 18px; color: var(--muted); text-align: center; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>mail-radar Weekly Report</h1>
      <div class="meta">Generated {esc(now_str)} · Read-only Gmail index</div>
    </header>

    <section class="kpis">
      <div class="kpi"><div class="num">{len(action_items)}</div><div class="lbl">Action Items Open</div></div>
      <div class="kpi"><div class="num">{len(price_alerts)}</div><div class="lbl">Price Hikes &amp; Renewals</div></div>
      <div class="kpi"><div class="num">{len(subs)}</div><div class="lbl">Tracked Vendors</div></div>
      <div class="kpi"><div class="num">{len(unsub_candidates)}</div><div class="lbl">Cleanup Candidates</div></div>
      <div class="kpi"><div class="num">{total_emails}</div><div class="lbl">Indexed Emails</div></div>
    </section>

    <h2>1. Action Needed Soon</h2>
    <div class="table-wrap">
      {('<table><thead><tr><th>Urgency</th><th>Item</th><th>Due</th><th>Details</th><th>Link</th></tr></thead><tbody>' + ''.join(action_rows_html) + '</tbody></table>') if action_rows_html else '<div class="empty">No open action items.</div>'}
    </div>

    <h2>2. Price Hikes &amp; Upcoming Renewals</h2>
    <div class="table-wrap">
      {('<table><thead><tr><th>Type</th><th>Vendor</th><th>Price</th><th>Effective</th><th>Summary</th><th>Link</th></tr></thead><tbody>' + ''.join(alert_rows_html) + '</tbody></table>') if alert_rows_html else '<div class="empty">No price hikes or upcoming renewals flagged.</div>'}
    </div>

    <h2>3. Subscription &amp; Recurring Charge Ledger</h2>
    <div class="table-wrap">
      {('<table><thead><tr><th>Vendor</th><th>Cadence</th><th>Latest</th><th>Previous</th><th>Last Seen</th><th>Renewal</th></tr></thead><tbody>' + ''.join(sub_rows_html) + '</tbody></table>') if sub_rows_html else '<div class="empty">No recurring charges logged yet.</div>'}
    </div>

    <h2>4. Spam &amp; Unsubscribe Candidates</h2>
    <div class="table-wrap">
      {('<table><thead><tr><th>Recommendation</th><th>Sender</th><th>Volume</th><th>Latest Subject</th><th>Action</th></tr></thead><tbody>' + ''.join(unsub_rows_html) + '</tbody></table>') if unsub_rows_html else '<div class="empty">No noisy unread senders detected.</div>'}
    </div>
  </div>
</body>
</html>
"""


def write_html_report(
    db: Database,
    cfg: Config,
    unsub_candidates: list[UnsubscribeCandidate],
    *,
    out_path: Path | None = None,
) -> Path:
    html_text = render_html_report(db, cfg, unsub_candidates)
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_text, encoding="utf-8")
        return out_path
    ensure_private_dir(cfg.reports_dir)
    dated = cfg.reports_dir / f"report-{date.today().isoformat()}.html"
    latest = cfg.reports_dir / "latest.html"
    dated.write_text(html_text, encoding="utf-8")
    latest.write_text(html_text, encoding="utf-8")
    return latest


def format_cli_summary(
    db: Database, unsub_candidates: list[UnsubscribeCandidate], report_path: Path | None = None
) -> str:
    today_iso = date.today().isoformat()
    actions = [dict(r) for r in db.list_action_items(("open",), include_snoozed_due=today_iso)]
    alerts = [dict(r) for r in db.list_price_alerts(("open",))]

    lines = [f"=== mail-radar Summary ({today_iso}) ==="]
    lines.append(f"\n[1] Action Needed Soon ({len(actions)})")
    if not actions:
        lines.append("  - None")
    for it in actions[:10]:
        due = f"due {it['due_date']} ({_days_until(it['due_date'])})" if it["due_date"] else "no date"
        lines.append(f"  - #{it['id']} [{it['urgency'].upper()}] {it['title']} ({it['vendor']}) — {due}")

    lines.append(f"\n[2] Price Hikes & Renewals ({len(alerts)})")
    if not alerts:
        lines.append("  - None")
    for al in alerts[:10]:
        if al["old_amount_cents"] and al["new_amount_cents"]:
            price = f"{_fmt_money(al['old_amount_cents'], al['currency'])} -> {_fmt_money(al['new_amount_cents'], al['currency'])}"
            if al["pct_change"]:
                price += f" (+{al['pct_change']:.1f}%)"
        else:
            price = _fmt_money(al["new_amount_cents"], al["currency"])
        eff = f" · effective {al['effective_date']}" if al["effective_date"] else ""
        lines.append(f"  - #{al['id']} [{al['alert_type']}] {al['vendor']}: {price}{eff}")

    lines.append(f"\n[3] Top Cleanup / Unsubscribe Candidates ({len(unsub_candidates)})")
    if not unsub_candidates:
        lines.append("  - None")
    for c in unsub_candidates[:8]:
        tag = {
            "safe_unsubscribe": "SAFE UNSUB" + (" (1-click)" if c.one_click else ""),
            "block_or_spam": "BLOCK/SPAM (do NOT click unsub)",
            "filter_archive": "FILTER/ARCHIVE",
        }[c.action]
        lines.append(f"  - [{tag}] {c.sender_email} ({c.unread_count}/{c.total_count} unread)")

    if report_path:
        lines.append(f"\nHTML report: {report_path}")
    return "\n".join(lines)
