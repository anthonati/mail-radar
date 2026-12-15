"""SQLite persistence layer for mail-radar."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mail_radar.config import ensure_private_dir

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    date_iso TEXT NOT NULL,
    received_ts INTEGER NOT NULL,
    from_name TEXT NOT NULL DEFAULT '',
    from_email TEXT NOT NULL DEFAULT '',
    from_domain TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    body_text TEXT NOT NULL DEFAULT '',
    labels_json TEXT NOT NULL DEFAULT '[]',
    is_unread INTEGER NOT NULL DEFAULT 0,
    list_id TEXT NOT NULL DEFAULT '',
    list_unsubscribe TEXT NOT NULL DEFAULT '',
    list_unsubscribe_post TEXT NOT NULL DEFAULT '',
    auth_spf TEXT NOT NULL DEFAULT '',
    auth_dkim TEXT NOT NULL DEFAULT '',
    auth_dmarc TEXT NOT NULL DEFAULT '',
    prefilter_bucket TEXT NOT NULL DEFAULT '',
    analyzed_at TEXT,
    gmail_url TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_emails_received_ts ON emails(received_ts DESC);
CREATE INDEX IF NOT EXISTS idx_emails_from_domain ON emails(from_domain);
CREATE INDEX IF NOT EXISTS idx_emails_analyzed_at ON emails(analyzed_at);

CREATE TABLE IF NOT EXISTS action_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    vendor TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    due_date TEXT,
    urgency TEXT NOT NULL DEFAULT 'medium',
    action_summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    snoozed_until TEXT,
    source_email_id TEXT NOT NULL DEFAULT '',
    source_gmail_url TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_action_items_status_due ON action_items(status, due_date);

CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id TEXT NOT NULL,
    vendor TEXT NOT NULL,
    vendor_key TEXT NOT NULL,
    plan_name TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    cadence TEXT NOT NULL DEFAULT 'unknown',
    charge_date TEXT NOT NULL,
    is_renewal_notice INTEGER NOT NULL DEFAULT 0,
    renewal_date TEXT,
    previous_amount_cents INTEGER,
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(email_id, vendor_key, amount_cents, charge_date)
);

CREATE INDEX IF NOT EXISTS idx_charges_vendor_date ON charges(vendor_key, charge_date);

CREATE TABLE IF NOT EXISTS price_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT UNIQUE NOT NULL,
    vendor TEXT NOT NULL,
    plan_name TEXT NOT NULL DEFAULT '',
    alert_type TEXT NOT NULL,
    old_amount_cents INTEGER,
    new_amount_cents INTEGER,
    currency TEXT NOT NULL DEFAULT 'USD',
    pct_change REAL,
    effective_date TEXT,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    source_email_id TEXT NOT NULL DEFAULT '',
    source_gmail_url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_price_alerts_status ON price_alerts(status, effective_date);

CREATE TABLE IF NOT EXISTS allowlist (
    pattern TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    emails_synced INTEGER NOT NULL DEFAULT 0,
    emails_analyzed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    summary TEXT NOT NULL DEFAULT ''
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_key(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()
    return re.sub(r"\s+", "-", cleaned)[:80]


@dataclass
class EmailRecord:
    id: str
    thread_id: str
    date_iso: str
    received_ts: int
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_text: str
    labels: list[str]
    is_unread: bool
    list_id: str = ""
    list_unsubscribe: str = ""
    list_unsubscribe_post: str = ""
    auth_spf: str = ""
    auth_dkim: str = ""
    auth_dmarc: str = ""
    prefilter_bucket: str = ""
    analyzed_at: str | None = None
    gmail_url: str = ""


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            ensure_private_dir(self.path.parent)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    # --- sync state ---

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_state(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO sync_state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    # --- emails ---

    def upsert_email(self, email: EmailRecord) -> bool:
        """Insert or refresh an email. Returns True if newly inserted."""
        existing = self.conn.execute("SELECT id FROM emails WHERE id = ?", (email.id,)).fetchone()
        gmail_url = email.gmail_url or f"https://mail.google.com/mail/u/0/#all/{email.id}"
        self.conn.execute(
            """
            INSERT INTO emails (
                id, thread_id, date_iso, received_ts, from_name, from_email, from_domain,
                subject, snippet, body_text, labels_json, is_unread,
                list_id, list_unsubscribe, list_unsubscribe_post,
                auth_spf, auth_dkim, auth_dmarc, prefilter_bucket, analyzed_at, gmail_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                labels_json = excluded.labels_json,
                is_unread = excluded.is_unread,
                prefilter_bucket = CASE
                    WHEN emails.prefilter_bucket = '' THEN excluded.prefilter_bucket
                    ELSE emails.prefilter_bucket
                END
            """,
            (
                email.id,
                email.thread_id,
                email.date_iso,
                email.received_ts,
                email.from_name,
                email.from_email,
                email.from_domain,
                email.subject,
                email.snippet,
                email.body_text,
                json.dumps(email.labels),
                1 if email.is_unread else 0,
                email.list_id,
                email.list_unsubscribe,
                email.list_unsubscribe_post,
                email.auth_spf,
                email.auth_dkim,
                email.auth_dmarc,
                email.prefilter_bucket,
                email.analyzed_at,
                gmail_url,
            ),
        )
        self.conn.commit()
        return existing is None

    def get_unanalyzed_emails(self, limit: int = 500) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM emails
                WHERE analyzed_at IS NULL
                ORDER BY received_ts DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        )

    def mark_emails_analyzed(self, email_ids: list[str], bucket_map: dict[str, str] | None = None) -> None:
        now = utc_now_iso()
        bucket_map = bucket_map or {}
        for eid in email_ids:
            bucket = bucket_map.get(eid)
            if bucket is not None:
                self.conn.execute(
                    "UPDATE emails SET analyzed_at = ?, prefilter_bucket = ? WHERE id = ?",
                    (now, bucket, eid),
                )
            else:
                self.conn.execute("UPDATE emails SET analyzed_at = ? WHERE id = ?", (now, eid))
        self.conn.commit()

    def reset_analysis(self) -> None:
        self.conn.execute("UPDATE emails SET analyzed_at = NULL")
        self.conn.commit()

    def email_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM emails").fetchone()
        return int(row["n"])

    # --- action items ---

    def upsert_action_item(
        self,
        *,
        title: str,
        vendor: str,
        category: str,
        due_date: str | None,
        urgency: str,
        action_summary: str,
        source_email_id: str,
        source_gmail_url: str,
    ) -> int:
        now = utc_now_iso()
        due_bucket = (due_date or "no-date")[:7]  # YYYY-MM groups reminders for the same renewal cycle
        dedup_key = f"{normalize_key(vendor or title)}|{normalize_key(category)}|{due_bucket}"
        existing = self.conn.execute(
            "SELECT id, status, urgency, due_date FROM action_items WHERE dedup_key = ?",
            (dedup_key,),
        ).fetchone()
        urgency_rank = {"high": 3, "medium": 2, "low": 1}
        if existing:
            best_urgency = (
                urgency
                if urgency_rank.get(urgency, 1) >= urgency_rank.get(existing["urgency"], 1)
                else existing["urgency"]
            )
            best_due = due_date or existing["due_date"]
            self.conn.execute(
                """
                UPDATE action_items
                SET title = ?, action_summary = ?, due_date = ?, urgency = ?,
                    source_email_id = ?, source_gmail_url = ?, last_seen_at = ?
                WHERE id = ?
                """,
                (
                    title,
                    action_summary,
                    best_due,
                    best_urgency,
                    source_email_id,
                    source_gmail_url,
                    now,
                    existing["id"],
                ),
            )
            self.conn.commit()
            return int(existing["id"])
        cur = self.conn.execute(
            """
            INSERT INTO action_items (
                dedup_key, title, vendor, category, due_date, urgency, action_summary,
                status, source_email_id, source_gmail_url, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
            """,
            (
                dedup_key,
                title,
                vendor,
                category,
                due_date,
                urgency,
                action_summary,
                source_email_id,
                source_gmail_url,
                now,
                now,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def list_action_items(
        self, statuses: tuple[str, ...] = ("open",), include_snoozed_due: str | None = None
    ) -> list[sqlite3.Row]:
        placeholders = ",".join("?" for _ in statuses)
        params: list[Any] = list(statuses)
        where = f"status IN ({placeholders})"
        if include_snoozed_due:
            where = f"({where} OR (status = 'snoozed' AND snoozed_until <= ?))"
            params.append(include_snoozed_due)
        return list(
            self.conn.execute(
                f"""
                SELECT * FROM action_items
                WHERE {where}
                ORDER BY
                    CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                    due_date ASC,
                    CASE urgency WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                    last_seen_at DESC
                """,
                params,
            ).fetchall()
        )

    def set_action_item_status(
        self, item_id: int, status: str, snoozed_until: str | None = None
    ) -> bool:
        cur = self.conn.execute(
            "UPDATE action_items SET status = ?, snoozed_until = ? WHERE id = ?",
            (status, snoozed_until, item_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    # --- charges & price alerts ---

    def insert_charge(
        self,
        *,
        email_id: str,
        vendor: str,
        plan_name: str,
        amount_cents: int,
        currency: str,
        cadence: str,
        charge_date: str,
        is_renewal_notice: bool = False,
        renewal_date: str | None = None,
        previous_amount_cents: int | None = None,
        notes: str = "",
    ) -> None:
        vendor_key = normalize_key(vendor)
        if not vendor_key or amount_cents <= 0:
            return
        self.conn.execute(
            """
            INSERT INTO charges (
                email_id, vendor, vendor_key, plan_name, amount_cents, currency,
                cadence, charge_date, is_renewal_notice, renewal_date,
                previous_amount_cents, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(email_id, vendor_key, amount_cents, charge_date) DO UPDATE SET
                plan_name = CASE WHEN excluded.plan_name != '' THEN excluded.plan_name ELSE charges.plan_name END,
                cadence = CASE WHEN excluded.cadence != 'unknown' THEN excluded.cadence ELSE charges.cadence END,
                renewal_date = COALESCE(excluded.renewal_date, charges.renewal_date),
                previous_amount_cents = COALESCE(excluded.previous_amount_cents, charges.previous_amount_cents),
                notes = CASE WHEN excluded.notes != '' THEN excluded.notes ELSE charges.notes END
            """,
            (
                email_id,
                vendor,
                vendor_key,
                plan_name,
                amount_cents,
                currency or "USD",
                cadence or "unknown",
                charge_date,
                1 if is_renewal_notice else 0,
                renewal_date,
                previous_amount_cents,
                notes,
            ),
        )
        self.conn.commit()

    def list_charges(self) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT c.*, e.gmail_url AS source_gmail_url, e.subject AS email_subject
                FROM charges c
                LEFT JOIN emails e ON e.id = c.email_id
                ORDER BY c.vendor_key ASC, c.charge_date ASC
                """
            ).fetchall()
        )

    def upsert_price_alert(
        self,
        *,
        dedup_key: str,
        vendor: str,
        plan_name: str,
        alert_type: str,
        old_amount_cents: int | None,
        new_amount_cents: int | None,
        currency: str,
        pct_change: float | None,
        effective_date: str | None,
        summary: str,
        source_email_id: str,
        source_gmail_url: str,
    ) -> int:
        now = utc_now_iso()
        existing = self.conn.execute(
            "SELECT id FROM price_alerts WHERE dedup_key = ?", (dedup_key,)
        ).fetchone()
        if existing:
            self.conn.execute(
                """
                UPDATE price_alerts
                SET old_amount_cents = COALESCE(?, old_amount_cents),
                    new_amount_cents = COALESCE(?, new_amount_cents),
                    pct_change = COALESCE(?, pct_change),
                    effective_date = COALESCE(?, effective_date),
                    summary = ?, source_email_id = ?, source_gmail_url = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    old_amount_cents,
                    new_amount_cents,
                    pct_change,
                    effective_date,
                    summary,
                    source_email_id,
                    source_gmail_url,
                    now,
                    existing["id"],
                ),
            )
            self.conn.commit()
            return int(existing["id"])
        cur = self.conn.execute(
            """
            INSERT INTO price_alerts (
                dedup_key, vendor, plan_name, alert_type, old_amount_cents, new_amount_cents,
                currency, pct_change, effective_date, summary, status,
                source_email_id, source_gmail_url, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
            """,
            (
                dedup_key,
                vendor,
                plan_name,
                alert_type,
                old_amount_cents,
                new_amount_cents,
                currency or "USD",
                pct_change,
                effective_date,
                summary,
                source_email_id,
                source_gmail_url,
                now,
                now,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def list_price_alerts(self, statuses: tuple[str, ...] = ("open",)) -> list[sqlite3.Row]:
        placeholders = ",".join("?" for _ in statuses)
        return list(
            self.conn.execute(
                f"""
                SELECT * FROM price_alerts
                WHERE status IN ({placeholders})
                ORDER BY
                    CASE alert_type
                        WHEN 'price_hike_notice' THEN 0
                        WHEN 'historical_price_hike' THEN 1
                        WHEN 'upcoming_renewal' THEN 2
                        ELSE 3
                    END,
                    CASE WHEN effective_date IS NULL THEN 1 ELSE 0 END,
                    effective_date ASC,
                    COALESCE(pct_change, 0) DESC
                """,
                statuses,
            ).fetchall()
        )

    def set_price_alert_status(self, alert_id: int, status: str) -> bool:
        cur = self.conn.execute(
            "UPDATE price_alerts SET status = ?, updated_at = ? WHERE id = ?",
            (status, utc_now_iso(), alert_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    # --- allowlist ---

    def add_allowlist(self, pattern: str, reason: str = "") -> None:
        pat = pattern.strip().lower()
        if not pat:
            return
        self.conn.execute(
            "INSERT INTO allowlist(pattern, reason, added_at) VALUES(?, ?, ?) "
            "ON CONFLICT(pattern) DO UPDATE SET reason = excluded.reason",
            (pat, reason, utc_now_iso()),
        )
        self.conn.commit()

    def remove_allowlist(self, pattern: str) -> bool:
        cur = self.conn.execute(
            "DELETE FROM allowlist WHERE pattern = ?", (pattern.strip().lower(),)
        )
        self.conn.commit()
        return cur.rowcount > 0

    def list_allowlist(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM allowlist ORDER BY pattern ASC").fetchall())

    def get_allowlist_set(self) -> set[str]:
        return {row["pattern"].lower() for row in self.list_allowlist()}

    # --- runs ---

    def start_run(self) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs(started_at, status) VALUES(?, 'running')", (utc_now_iso(),)
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(
        self, run_id: int, *, emails_synced: int, emails_analyzed: int, status: str, summary: str
    ) -> None:
        self.conn.execute(
            """
            UPDATE runs
            SET finished_at = ?, emails_synced = ?, emails_analyzed = ?, status = ?, summary = ?
            WHERE id = ?
            """,
            (utc_now_iso(), emails_synced, emails_analyzed, status, summary, run_id),
        )
        self.conn.commit()

    def latest_runs(self, limit: int = 5) -> list[sqlite3.Row]:
        return list(
            self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        )
