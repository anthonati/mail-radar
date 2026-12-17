"""Hardened localhost-only HTTP server for `mail-radar serve`."""

from __future__ import annotations

import hmac
import json
import re
import secrets
from datetime import date, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mail_radar.analyzers import compute_unsubscribe_candidates
from mail_radar.config import Config
from mail_radar.db import Database
from mail_radar.report import build_dashboard_data

WEB_DIR = Path(__file__).resolve().parent / "web"

STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cache-Control": "no-store",
}

_ITEM_STATUS_RE = re.compile(r"^/api/items/(\d+)/status$")
_ALERT_STATUS_RE = re.compile(r"^/api/alerts/(\d+)/status$")
_MAX_BODY_BYTES = 16384


def create_server(cfg: Config, *, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Create a localhost-only ThreadingHTTPServer with CSRF and Host header protection."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(
            f"Refusing to bind mail-radar to non-loopback address {host!r}. Use 127.0.0.1."
        )

    csrf_token = secrets.token_urlsafe(32)

    class RadarHandler(BaseHTTPRequestHandler):
        def _send_security_headers(self) -> None:
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)

        def _valid_host(self) -> bool:
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            actual_port = self.server.server_port
            allowed = {
                f"127.0.0.1:{actual_port}",
                f"localhost:{actual_port}",
                f"[::1]:{actual_port}",
                "127.0.0.1",
                "localhost",
            }
            return host_hdr in allowed

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self._send_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return None
            if length <= 0 or length > _MAX_BODY_BYTES:
                return None
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None
            return parsed if isinstance(parsed, dict) else None

        def _check_csrf(self) -> bool:
            sent = (self.headers.get("X-CSRF-Token") or "").strip()
            return bool(sent) and hmac.compare_digest(sent, csrf_token)

        def do_GET(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host header"})
                return

            path = self.path.split("?", 1)[0]
            if path in STATIC_FILES:
                fname, ctype = STATIC_FILES[path]
                target = WEB_DIR / fname
                body = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self._send_security_headers()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/state":
                with Database(cfg.db_path) as db:
                    unsub = compute_unsubscribe_candidates(db, cfg)
                    payload = build_dashboard_data(db, cfg, unsub, mode="local")
                self._send_json(HTTPStatus.OK, {"csrf_token": csrf_token, "payload": payload})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host header"})
                return
            if not self._check_csrf():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid X-CSRF-Token"})
                return

            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
                return

            path = self.path.split("?", 1)[0]

            m_item = _ITEM_STATUS_RE.match(path)
            if m_item:
                item_id = int(m_item.group(1))
                new_status = str(body.get("status") or "")
                if new_status not in ("open", "done", "snoozed", "dismissed"):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid status"})
                    return
                snoozed_until = None
                if new_status == "snoozed":
                    days = max(1, min(365, int(body.get("days") or 7)))
                    snoozed_until = (date.today() + timedelta(days=days)).isoformat()
                with Database(cfg.db_path) as db:
                    ok = db.set_action_item_status(item_id, new_status, snoozed_until=snoozed_until)
                if not ok:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Item not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            m_alert = _ALERT_STATUS_RE.match(path)
            if m_alert:
                alert_id = int(m_alert.group(1))
                new_status = str(body.get("status") or "")
                if new_status not in ("open", "acknowledged", "dismissed"):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid status"})
                    return
                with Database(cfg.db_path) as db:
                    ok = db.set_price_alert_status(alert_id, new_status)
                if not ok:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Alert not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/allowlist":
                action = str(body.get("action") or "")
                pattern = str(body.get("pattern") or "").strip().lower()
                if action not in ("add", "remove") or not pattern or len(pattern) > 254:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid allowlist request"})
                    return
                with Database(cfg.db_path) as db:
                    if action == "add":
                        db.add_allowlist(pattern, str(body.get("reason") or "")[:160])
                    else:
                        db.remove_allowlist(pattern)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer((host, port), RadarHandler)
    return server
