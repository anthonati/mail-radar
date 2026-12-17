"""Command-line interface for mail-radar."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import urllib.error
import webbrowser
from datetime import date, timedelta
from pathlib import Path

from mail_radar.analyzers import analyze_unanalyzed_emails, compute_unsubscribe_candidates
from mail_radar.config import Config, ensure_private_dir, load_config, save_config
from mail_radar.db import Database, utc_now_iso
from mail_radar.demo import seed_demo_emails
from mail_radar.demo_site import build_static_demo_site
from mail_radar.gmail import RECEIPT_BACKFILL_QUERY, GmailAuthError, GmailClient, run_oauth_flow
from mail_radar.llm import SUPPORTED_BACKENDS, create_extractor
from mail_radar.report import format_cli_summary, write_html_report
from mail_radar.schedule import install_schedule, plist_path, render_plist_xml, uninstall_schedule
from mail_radar.server import create_server
from mail_radar.telegram import format_telegram_digest, send_telegram_digest


def sync_gmail(
    db: Database,
    cfg: Config,
    *,
    months: int | None = None,
    receipt_months: int | None = None,
    full: bool = False,
) -> int:
    client = GmailClient(cfg)
    profile = client.get_profile()
    if profile.get("emailAddress"):
        db.set_state("user_email", str(profile["emailAddress"]))
    current_hid = str(profile.get("historyId") or "")

    last_hid = None if full else db.get_state("last_history_id")
    message_ids: list[str] = []

    if last_hid:
        try:
            message_ids, new_hid = client.list_history_message_ids(last_hid)
            if new_hid:
                current_hid = new_hid
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                message_ids = client.list_message_ids(
                    "newer_than:14d -in:sent -in:drafts -in:chats", max_results=400
                )
            else:
                raise
    else:
        backfill_m = months if months is not None else cfg.backfill_months
        receipt_m = receipt_months if receipt_months is not None else cfg.receipt_backfill_months
        main_days = max(1, int(backfill_m) * 30)
        main_ids = client.list_message_ids(
            f"newer_than:{main_days}d -in:sent -in:drafts -in:chats",
            max_results=cfg.max_backfill_messages,
        )
        seen = set(main_ids)
        message_ids = list(main_ids)

        if receipt_m > backfill_m:
            receipt_days = int(receipt_m) * 30
            extra_ids = client.list_message_ids(
                f"{RECEIPT_BACKFILL_QUERY} newer_than:{receipt_days}d older_than:{main_days}d",
                max_results=cfg.max_receipt_messages,
            )
            for eid in extra_ids:
                if eid not in seen:
                    seen.add(eid)
                    message_ids.append(eid)
        db.set_state("backfill_completed_at", utc_now_iso())

    existing_ids = {r["id"] for r in db.conn.execute("SELECT id FROM emails").fetchall()}
    to_fetch = [mid for mid in message_ids if mid not in existing_ids]

    synced = 0
    for mid in to_fetch:
        rec = client.fetch_message(mid)
        if db.upsert_email(rec):
            synced += 1

    if current_hid:
        db.set_state("last_history_id", current_hid)
    db.set_state("last_sync_at", utc_now_iso())
    return synced


def _open_file(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)


def _prompt(label: str, default: str) -> str:
    val = input(f"{label} [{default}]: ").strip()
    return val or default


def _cmd_init(args: argparse.Namespace, cfg: Config) -> int:
    ensure_private_dir(cfg.home_path)
    if args.non_interactive:
        if args.backend:
            cfg.llm_backend = args.backend
        if args.model:
            cfg.llm_model = args.model
        if args.months:
            cfg.backfill_months = args.months
        if args.receipt_months:
            cfg.receipt_backfill_months = args.receipt_months
        path = save_config(cfg)
        print(f"Saved config to {path}")
        return 0

    print("mail-radar setup wizard (all settings stay local in ~/.mail-radar/config.json)\n")
    print(f"Available LLM backends: {', '.join(SUPPORTED_BACKENDS)}")
    backend = _prompt("LLM backend", cfg.llm_backend).lower()
    if backend not in SUPPORTED_BACKENDS:
        print(f"Unsupported backend {backend!r}; keeping {cfg.llm_backend}.", file=sys.stderr)
    else:
        cfg.llm_backend = backend

    default_models = {
        "claude": "haiku",
        "ollama": "qwen2.5:7b",
        "gemini-api": "gemini-2.5-flash",
        "openai-api": "gpt-4o-mini",
        "agy": "",
        "codex": "",
        "heuristic": "",
    }
    cfg.llm_model = _prompt("Model name", default_models.get(cfg.llm_backend, cfg.llm_model))
    cfg.backfill_months = int(_prompt("General backfill months", str(cfg.backfill_months)))
    cfg.receipt_backfill_months = int(
        _prompt("Targeted receipt/renewal backfill months", str(cfg.receipt_backfill_months))
    )

    if cfg.llm_backend == "ollama":
        cfg.ollama_host = _prompt("Ollama host URL", cfg.ollama_host)
    elif cfg.llm_backend == "openai-api":
        cfg.openai_base_url = _prompt("OpenAI-compatible base URL", cfg.openai_base_url)

    path = save_config(cfg)
    print(f"\nSaved config to {path} (permissions 0600).")
    print("Next step: python3 -m mail_radar auth --client-secret /path/to/client_secret.json")
    return 0


def _cmd_auth(args: argparse.Namespace, cfg: Config) -> int:
    ensure_private_dir(cfg.home_path)
    if args.client_secret:
        src = Path(args.client_secret).expanduser()
        if not src.exists():
            print(f"Error: client secret file not found: {src}", file=sys.stderr)
            return 1
        shutil.copyfile(src, cfg.client_secret_path)
        cfg.client_secret_path.chmod(0o600)
        print(f"Copied OAuth client file to {cfg.client_secret_path}")

    run_oauth_flow(cfg, open_browser=not args.no_browser)
    save_config(cfg)
    print(f"Saved read-only Gmail OAuth token to {cfg.token_path}")
    return 0


def _cmd_sync(args: argparse.Namespace, cfg: Config) -> int:
    with Database(cfg.db_path) as db:
        synced = sync_gmail(
            db,
            cfg,
            months=args.months,
            receipt_months=args.receipt_months,
            full=args.full,
        )
        print(f"Synced {synced} new email(s). Total indexed: {db.email_count()}.")
    return 0


def _cmd_analyze(args: argparse.Namespace, cfg: Config) -> int:
    if args.backend:
        cfg.llm_backend = args.backend
    if args.model:
        cfg.llm_model = args.model
    extractor = create_extractor(cfg)
    with Database(cfg.db_path) as db:
        if args.reanalyze:
            db.reset_analysis()
        summary = analyze_unanalyzed_emails(db, cfg, extractor, limit=args.limit)
        print(
            f"Reviewed {summary.emails_reviewed} email(s): "
            f"{summary.candidates_sent_to_llm} sent to {cfg.llm_backend}, "
            f"{summary.skipped_prefilter} skipped by pre-filter.\n"
            f"Action items: {summary.action_items_upserted}, "
            f"charges: {summary.charges_recorded}, "
            f"price alerts: {summary.price_alerts_upserted}, "
            f"historical hikes: {summary.historical_hikes_found}."
        )
        for err in summary.errors:
            print(f"Warning: {err}", file=sys.stderr)
    return 0


def _cmd_report(args: argparse.Namespace, cfg: Config) -> int:
    with Database(cfg.db_path) as db:
        unsub = compute_unsubscribe_candidates(db, cfg)
        out = Path(args.out).expanduser() if args.out else None
        report_path = write_html_report(db, cfg, unsub, out_path=out)
        print(format_cli_summary(db, unsub, report_path))
        if args.open:
            _open_file(report_path)
    return 0


def _cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    server = create_server(cfg, host="127.0.0.1", port=args.port)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Serving mail-radar UI on {url} (localhost-only, CSRF-protected). Press Ctrl-C to stop.")
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def _cmd_build_demo(args: argparse.Namespace, cfg: Config) -> int:
    out_dir = Path(args.out).expanduser()
    index_path = build_static_demo_site(out_dir, backend=args.backend, model=args.model or "")
    print(f"Built static interactive demo site at {out_dir} (entry: {index_path})")
    return 0


def _cmd_digest(args: argparse.Namespace, cfg: Config) -> int:
    with Database(cfg.db_path) as db:
        unsub = compute_unsubscribe_candidates(db, cfg)
        latest_report = cfg.reports_dir / "latest.html"
        report_path = latest_report if latest_report.exists() else None
        msg = format_telegram_digest(db, unsub, report_path=report_path)
        if not args.send:
            print("--- Telegram Digest Preview (dry-run) ---")
            print(msg)
            return 0
        res = send_telegram_digest(cfg, msg, dry_run=False)
        if not res.get("ok"):
            print(f"Telegram failed: {res}", file=sys.stderr)
            return 1
        print("Telegram weekly digest sent.")
    return 0


def _cmd_run(args: argparse.Namespace, cfg: Config) -> int:
    if args.backend:
        cfg.llm_backend = args.backend
    if args.model:
        cfg.llm_model = args.model

    with Database(cfg.db_path) as db:
        run_id = db.start_run()
        synced = 0
        analyzed = 0
        try:
            if not args.skip_sync:
                synced = sync_gmail(
                    db,
                    cfg,
                    months=args.months,
                    receipt_months=args.receipt_months,
                    full=args.full,
                )
            extractor = create_extractor(cfg)
            summary = analyze_unanalyzed_emails(db, cfg, extractor, limit=args.limit)
            analyzed = summary.emails_reviewed
            unsub = compute_unsubscribe_candidates(db, cfg)
            report_path = write_html_report(db, cfg, unsub)
            print(format_cli_summary(db, unsub, report_path))

            if args.send_telegram:
                msg = format_telegram_digest(db, unsub, report_path=report_path)
                res = send_telegram_digest(cfg, msg, dry_run=False)
                if not res.get("ok"):
                    raise RuntimeError(f"Telegram error: {res}")
                print("Telegram weekly digest sent.")

            if args.open:
                _open_file(report_path)

            status = "completed_with_warnings" if summary.errors else "completed"
            db.finish_run(
                run_id,
                emails_synced=synced,
                emails_analyzed=analyzed,
                status=status,
                summary=(
                    f"candidates={summary.candidates_sent_to_llm}, "
                    f"alerts={summary.price_alerts_upserted + summary.historical_hikes_found}"
                ),
            )
            return 0
        except Exception as exc:
            db.finish_run(
                run_id,
                emails_synced=synced,
                emails_analyzed=analyzed,
                status="failed",
                summary=str(exc)[:300],
            )
            raise


def _cmd_items(args: argparse.Namespace, cfg: Config) -> int:
    with Database(cfg.db_path) as db:
        action = args.items_action or "list"
        if action == "list":
            statuses = ("open", "snoozed", "done", "dismissed") if args.all else ("open", "snoozed")
            rows = db.list_action_items(statuses)
            if not rows:
                print("No action items.")
                return 0
            for r in rows:
                due = r["due_date"] or "no date"
                print(f"#{r['id']} [{r['status']}] [{r['urgency']}] {r['title']} ({r['vendor']}) — due {due}")
            return 0
        if action == "done":
            ok = db.set_action_item_status(args.id, "done")
        elif action == "dismiss":
            ok = db.set_action_item_status(args.id, "dismissed")
        elif action == "snooze":
            until = (date.today() + timedelta(days=args.days)).isoformat()
            ok = db.set_action_item_status(args.id, "snoozed", snoozed_until=until)
        else:
            return 1
        print(f"Updated action item #{args.id}." if ok else f"Action item #{args.id} not found.")
        return 0 if ok else 1


def _cmd_alerts(args: argparse.Namespace, cfg: Config) -> int:
    with Database(cfg.db_path) as db:
        action = args.alerts_action or "list"
        if action == "list":
            statuses = ("open", "acknowledged", "dismissed") if args.all else ("open",)
            rows = db.list_price_alerts(statuses)
            if not rows:
                print("No price alerts.")
                return 0
            for r in rows:
                print(f"#{r['id']} [{r['status']}] [{r['alert_type']}] {r['vendor']} — {r['summary']}")
            return 0
        target = "acknowledged" if action == "ack" else "dismissed"
        ok = db.set_price_alert_status(args.id, target)
        print(f"Updated alert #{args.id} -> {target}." if ok else f"Alert #{args.id} not found.")
        return 0 if ok else 1


def _cmd_allowlist(args: argparse.Namespace, cfg: Config) -> int:
    with Database(cfg.db_path) as db:
        action = args.allow_action or "list"
        if action == "list":
            rows = db.list_allowlist()
            if not rows:
                print("Allowlist is empty.")
                return 0
            for r in rows:
                reason = f" ({r['reason']})" if r["reason"] else ""
                print(f"- {r['pattern']}{reason}")
            return 0
        if action == "add":
            db.add_allowlist(args.pattern, args.reason or "")
            print(f"Added {args.pattern.lower()} to allowlist.")
            return 0
        if action == "remove":
            ok = db.remove_allowlist(args.pattern)
            print(f"Removed {args.pattern.lower()}." if ok else f"{args.pattern} not in allowlist.")
            return 0 if ok else 1
    return 0


def _cmd_schedule(args: argparse.Namespace, cfg: Config) -> int:
    if args.weekday is not None:
        cfg.schedule_weekday = args.weekday
    if args.hour is not None:
        cfg.schedule_hour = args.hour
    action = args.schedule_action or "show"
    if action == "show":
        print(f"Target plist: {plist_path()}\n")
        print(render_plist_xml(cfg, send_telegram=not args.no_telegram))
        return 0
    if action == "install":
        save_config(cfg)
        target = install_schedule(cfg, send_telegram=not args.no_telegram)
        print(f"Installed weekly launchd job at {target}")
        return 0
    if action == "uninstall":
        removed = uninstall_schedule()
        print("Uninstalled weekly schedule." if removed else "No weekly schedule installed.")
        return 0
    return 0


def _cmd_demo(args: argparse.Namespace, cfg: Config) -> int:
    demo_dir = Path(args.out_dir).expanduser() if args.out_dir else cfg.home_path / "demo"
    demo_cfg = load_config(demo_dir)
    demo_cfg.llm_backend = args.backend
    if args.model:
        demo_cfg.llm_model = args.model

    with Database(demo_cfg.db_path) as db:
        inserted = seed_demo_emails(db)
        extractor = create_extractor(demo_cfg)
        summary = analyze_unanalyzed_emails(db, demo_cfg, extractor)
        unsub = compute_unsubscribe_candidates(db, demo_cfg)
        report_path = write_html_report(db, demo_cfg, unsub)
        digest_preview = format_telegram_digest(db, unsub, report_path=report_path)

        print(
            f"Demo seeded {inserted} synthetic emails in {demo_dir} "
            f"(backend={demo_cfg.llm_backend}, candidates={summary.candidates_sent_to_llm}, "
            f"skipped={summary.skipped_prefilter}).\n"
        )
        print(format_cli_summary(db, unsub, report_path))
        print("\n--- Telegram Weekly Digest Preview ---")
        print(digest_preview)
        if args.open:
            _open_file(report_path)
    return 0


def _cmd_status(args: argparse.Namespace, cfg: Config) -> int:
    print(f"Data dir:      {cfg.home_path}")
    print(f"OAuth client:  {'present' if cfg.client_secret_path.exists() else 'missing'} ({cfg.client_secret_path})")
    print(f"OAuth token:   {'present' if cfg.token_path.exists() else 'not authenticated'}")
    print(f"LLM backend:   {cfg.llm_backend} (model={cfg.llm_model})")
    print(f"Backfill:      {cfg.backfill_months}m general / {cfg.receipt_backfill_months}m receipts")
    print(f"Schedule:      {'installed' if plist_path().exists() else 'not installed'} ({plist_path()})")
    if cfg.db_path.exists():
        with Database(cfg.db_path) as db:
            print(f"Account:       {db.get_state('user_email', 'unknown')}")
            print(f"Last sync:     {db.get_state('last_sync_at', 'never')}")
            print(f"Indexed mail:  {db.email_count()}")
            print(f"Open actions:  {len(db.list_action_items(('open',)))}")
            print(f"Price alerts:  {len(db.list_price_alerts(('open',)))}")
            print(f"Charges:       {len(db.list_charges())}")
    else:
        print("Database:      not initialized yet")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mail-radar",
        description="Personal Gmail radar for deadlines, price hikes, and unsubscribe candidates.",
    )
    p.add_argument("--data-dir", help="Override data directory (default: ~/.mail-radar)")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Interactive local setup wizard")
    p_init.add_argument("--non-interactive", action="store_true", help="Write config from flags without prompting")
    p_init.add_argument("--backend", choices=list(SUPPORTED_BACKENDS))
    p_init.add_argument("--model")
    p_init.add_argument("--months", type=int)
    p_init.add_argument("--receipt-months", type=int)

    p_auth = sub.add_parser("auth", help="Authorize read-only Gmail access via OAuth2 PKCE")
    p_auth.add_argument("--client-secret", help="Path to Google Desktop OAuth client_secret.json")
    p_auth.add_argument("--no-browser", action="store_true", help="Print auth URL without opening browser")

    p_sync = sub.add_parser("sync", help="Sync Gmail messages into local SQLite")
    p_sync.add_argument("--months", type=int, help="General backfill months (default: 4)")
    p_sync.add_argument("--receipt-months", type=int, help="Targeted receipt/renewal backfill months (default: 14)")
    p_sync.add_argument("--full", action="store_true", help="Ignore last historyId and run full backfill query")

    p_an = sub.add_parser("analyze", help="Analyze unanalyzed emails using configured LLM backend")
    p_an.add_argument("--backend", choices=list(SUPPORTED_BACKENDS), help="Extractor backend")
    p_an.add_argument("--model", help="Model name for backend")
    p_an.add_argument("--limit", type=int, default=500, help="Max emails to analyze")
    p_an.add_argument("--reanalyze", action="store_true", help="Re-run analysis across all indexed emails")

    p_rep = sub.add_parser("report", help="Generate local HTML report and print CLI summary")
    p_rep.add_argument("--open", action="store_true", help="Open HTML report in default browser")
    p_rep.add_argument("--out", help="Write HTML report to a custom file path")

    p_srv = sub.add_parser("serve", help="Run hardened localhost-only interactive web UI")
    p_srv.add_argument("--port", type=int, default=8765, help="Localhost port (default: 8765)")
    p_srv.add_argument("--open", action="store_true", help="Open UI in default browser")

    p_bd = sub.add_parser("build-demo", help="Build static Vercel-ready interactive demo site")
    p_bd.add_argument("--out", default="demo-site", help="Output directory (default: demo-site)")
    p_bd.add_argument("--backend", choices=list(SUPPORTED_BACKENDS), default="heuristic")
    p_bd.add_argument("--model", help="Optional model override")

    p_dig = sub.add_parser("digest", help="Preview or send Telegram weekly digest")
    p_dig.add_argument("--send", action="store_true", help="Actually send via Telegram (default: dry-run preview)")

    p_run = sub.add_parser("run", help="Run full weekly pipeline (sync -> analyze -> report -> optional Telegram)")
    p_run.add_argument("--skip-sync", action="store_true", help="Skip Gmail sync and analyze existing DB")
    p_run.add_argument("--months", type=int, help="General backfill months")
    p_run.add_argument("--receipt-months", type=int, help="Targeted receipt/renewal backfill months")
    p_run.add_argument("--full", action="store_true", help="Force full backfill sync")
    p_run.add_argument("--backend", choices=list(SUPPORTED_BACKENDS), help="Extractor backend")
    p_run.add_argument("--model", help="Model name for backend")
    p_run.add_argument("--limit", type=int, default=500, help="Max emails to analyze")
    p_run.add_argument("--send-telegram", action="store_true", help="Send weekly digest via Telegram")
    p_run.add_argument("--open", action="store_true", help="Open generated HTML report")

    p_it = sub.add_parser("items", help="Manage tracked action items")
    it_sub = p_it.add_subparsers(dest="items_action")
    p_it_list = it_sub.add_parser("list", help="List action items")
    p_it_list.add_argument("--all", action="store_true", help="Include done and dismissed items")
    p_it_done = it_sub.add_parser("done", help="Mark an action item done")
    p_it_done.add_argument("id", type=int)
    p_it_dis = it_sub.add_parser("dismiss", help="Dismiss an action item")
    p_it_dis.add_argument("id", type=int)
    p_it_snz = it_sub.add_parser("snooze", help="Snooze an action item")
    p_it_snz.add_argument("id", type=int)
    p_it_snz.add_argument("--days", type=int, default=7)

    p_al = sub.add_parser("alerts", help="Manage price hike & renewal alerts")
    al_sub = p_al.add_subparsers(dest="alerts_action")
    p_al_list = al_sub.add_parser("list", help="List price alerts")
    p_al_list.add_argument("--all", action="store_true", help="Include acknowledged and dismissed alerts")
    p_al_ack = al_sub.add_parser("ack", help="Acknowledge an alert")
    p_al_ack.add_argument("id", type=int)
    p_al_dis = al_sub.add_parser("dismiss", help="Dismiss an alert")
    p_al_dis.add_argument("id", type=int)

    p_aw = sub.add_parser("allowlist", help="Manage protected sender/domain allowlist")
    aw_sub = p_aw.add_subparsers(dest="allow_action")
    aw_sub.add_parser("list", help="List allowlisted senders/domains")
    p_aw_add = aw_sub.add_parser("add", help="Add sender email or domain to allowlist")
    p_aw_add.add_argument("pattern")
    p_aw_add.add_argument("--reason", default="")
    p_aw_rm = aw_sub.add_parser("remove", help="Remove sender email or domain from allowlist")
    p_aw_rm.add_argument("pattern")

    p_sch = sub.add_parser("schedule", help="Manage weekly macOS launchd job")
    p_sch.add_argument("schedule_action", nargs="?", choices=["show", "install", "uninstall"], default="show")
    p_sch.add_argument("--weekday", type=int, help="0=Sunday .. 6=Saturday (default: 0)")
    p_sch.add_argument("--hour", type=int, help="Hour 0-23 (default: 9)")
    p_sch.add_argument("--no-telegram", action="store_true", help="Run report only without Telegram push")

    p_demo = sub.add_parser("demo", help="Run full pipeline on synthetic demo emails (no Gmail OAuth needed)")
    p_demo.add_argument("--backend", choices=list(SUPPORTED_BACKENDS), default="heuristic")
    p_demo.add_argument("--model", help="Optional model override")
    p_demo.add_argument("--out-dir", help="Directory for synthetic demo DB and HTML report")
    p_demo.add_argument("--open", action="store_true", help="Open generated demo HTML report")

    sub.add_parser("status", help="Show local setup, sync, and database status")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(args.data_dir)

    dispatch = {
        "init": _cmd_init,
        "auth": _cmd_auth,
        "sync": _cmd_sync,
        "analyze": _cmd_analyze,
        "report": _cmd_report,
        "serve": _cmd_serve,
        "build-demo": _cmd_build_demo,
        "digest": _cmd_digest,
        "run": _cmd_run,
        "items": _cmd_items,
        "alerts": _cmd_alerts,
        "allowlist": _cmd_allowlist,
        "schedule": _cmd_schedule,
        "demo": _cmd_demo,
        "status": _cmd_status,
    }
    try:
        return dispatch[args.command](args, cfg)
    except GmailAuthError as exc:
        print(f"Auth error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
