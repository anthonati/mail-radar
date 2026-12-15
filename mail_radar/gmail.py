"""Pure-stdlib Gmail API v1 client (read-only OAuth2 PKCE + incremental sync)."""

from __future__ import annotations

import base64
import email.utils
import hashlib
import html
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from mail_radar.config import Config, GMAIL_READONLY_SCOPE, write_private_file
from mail_radar.db import EmailRecord

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"

RECEIPT_BACKFILL_QUERY = (
    '(receipt OR invoice OR renewal OR "price increase" OR "rate change" '
    'OR "new rate" OR policy OR billing OR subscription OR membership OR registration) '
    "-in:sent -in:drafts -in:chats"
)


class GmailAuthError(RuntimeError):
    """Raised when OAuth credentials are missing or invalid."""


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "head", "noscript"):
            self._skip_depth += 1
        elif t in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "head", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._chunks))
        raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def html_to_text(markup: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(markup)
    parser.close()
    return parser.get_text()


def _b64url_decode(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _extract_body_from_payload(payload: dict[str, Any]) -> str:
    """Prefer text/plain; fall back to cleaned text/html."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def walk(part: dict[str, Any]) -> None:
        mime = (part.get("mimeType") or "").lower()
        body_data = (part.get("body") or {}).get("data")
        if body_data:
            if mime == "text/plain":
                plain_parts.append(_b64url_decode(body_data))
            elif mime == "text/html":
                html_parts.append(_b64url_decode(body_data))
        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    if plain_parts:
        text = "\n".join(p.strip() for p in plain_parts if p.strip())
    elif html_parts:
        text = html_to_text("\n".join(html_parts))
    else:
        text = ""
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:20000]


def _parse_auth_results(header_val: str) -> tuple[str, str, str]:
    val = (header_val or "").lower()
    spf = (re.search(r"\bspf=(pass|fail|softfail|neutral|none|temperror|permerror)", val) or [None, ""])[1]
    dkim = (re.search(r"\bdkim=(pass|fail|neutral|none|temperror|permerror)", val) or [None, ""])[1]
    dmarc = (re.search(r"\bdmarc=(pass|fail|bestguesspass|none)", val) or [None, ""])[1]
    return spf, dkim, dmarc


def parse_gmail_message(raw: dict[str, Any]) -> EmailRecord:
    payload = raw.get("payload") or {}
    headers: dict[str, str] = {}
    auth_headers: list[str] = []
    for h in payload.get("headers") or []:
        name = (h.get("name") or "").lower()
        val = h.get("value") or ""
        if name == "authentication-results":
            auth_headers.append(val)
        elif name not in headers:
            headers[name] = val

    from_name, from_addr = email.utils.parseaddr(headers.get("from", ""))
    from_addr = from_addr.lower().strip()
    from_domain = from_addr.split("@", 1)[1] if "@" in from_addr else ""

    internal_ms = int(raw.get("internalDate") or 0)
    if internal_ms:
        dt = datetime.fromtimestamp(internal_ms / 1000.0, tz=timezone.utc)
    else:
        try:
            dt = email.utils.parsedate_to_datetime(headers.get("date", ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
        except Exception:
            dt = datetime.now(timezone.utc)

    labels = list(raw.get("labelIds") or [])
    spf, dkim, dmarc = _parse_auth_results(" ; ".join(auth_headers))
    body_text = _extract_body_from_payload(payload)
    snippet = html.unescape(raw.get("snippet") or "").strip()

    msg_id = str(raw["id"])
    return EmailRecord(
        id=msg_id,
        thread_id=str(raw.get("threadId") or msg_id),
        date_iso=dt.replace(microsecond=0).isoformat(),
        received_ts=int(dt.timestamp()),
        from_name=from_name.strip(),
        from_email=from_addr,
        from_domain=from_domain,
        subject=headers.get("subject", "").strip(),
        snippet=snippet,
        body_text=body_text or snippet,
        labels=labels,
        is_unread="UNREAD" in labels,
        list_id=headers.get("list-id", "").strip(),
        list_unsubscribe=headers.get("list-unsubscribe", "").strip(),
        list_unsubscribe_post=headers.get("list-unsubscribe-post", "").strip(),
        auth_spf=spf,
        auth_dkim=dkim,
        auth_dmarc=dmarc,
        gmail_url=f"https://mail.google.com/mail/u/0/#all/{msg_id}",
    )


def _load_client_secret(path: Path) -> tuple[str, str]:
    if not path.exists():
        raise GmailAuthError(
            f"Missing Google OAuth client file at {path}.\n"
            "Download a Desktop App OAuth client JSON from Google Cloud Console and save it there "
            "(or pass --client-secret /path/to/client_secret.json)."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    section = data.get("installed") or data.get("web") or data
    client_id = section.get("client_id")
    client_secret = section.get("client_secret", "")
    if not client_id:
        raise GmailAuthError(f"Invalid OAuth client file at {path}: missing client_id.")
    return client_id, client_secret


def _post_form(url: str, payload: dict[str, str]) -> dict[str, Any]:
    encoded = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise GmailAuthError(f"OAuth token request failed ({exc.code}): {body[:300]}") from exc


def run_oauth_flow(cfg: Config, open_browser: bool = True) -> dict[str, Any]:
    """Run read-only Google OAuth2 Desktop flow with PKCE and save token.json (0600)."""
    client_id, client_secret = _load_client_secret(cfg.client_secret_path)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if "error" in qs:
                result["error"] = qs["error"][0]
                body = b"<h2>Authorization cancelled or failed. You can close this tab.</h2>"
            elif qs.get("state", [""])[0] != state:
                result["error"] = "state_mismatch"
                body = b"<h2>OAuth state mismatch. Please retry.</h2>"
            else:
                result["code"] = qs.get("code", [""])[0]
                body = b"<h2>mail-radar authorized (read-only). You can close this tab.</h2>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_READONLY_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{AUTH_URI}?{urllib.parse.urlencode(params)}"
    print(f"Authorize mail-radar (read-only Gmail access):\n{auth_url}\n")
    if open_browser:
        webbrowser.open(auth_url)

    server.timeout = 300
    server.handle_request()
    server.server_close()

    if "error" in result:
        raise GmailAuthError(f"Google authorization failed: {result['error']}")
    code = result.get("code")
    if not code:
        raise GmailAuthError("Timed out waiting for OAuth callback.")

    token_req = {
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }
    if client_secret:
        token_req["client_secret"] = client_secret

    token_data = _post_form(TOKEN_URI, token_req)
    token_data["expires_at"] = int(time.time()) + int(token_data.get("expires_in", 3600)) - 60
    token_data["scope"] = GMAIL_READONLY_SCOPE
    write_private_file(cfg.token_path, json.dumps(token_data, indent=2) + "\n")
    return token_data


class GmailClient:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._token = self._load_token()

    def _load_token(self) -> dict[str, Any]:
        if not self.cfg.token_path.exists():
            raise GmailAuthError(
                f"Not authenticated yet (missing {self.cfg.token_path}). Run: mail-radar auth"
            )
        return json.loads(self.cfg.token_path.read_text(encoding="utf-8"))

    def _ensure_access_token(self) -> str:
        now = int(time.time())
        if self._token.get("access_token") and now < int(self._token.get("expires_at", 0)):
            return str(self._token["access_token"])
        refresh_token = self._token.get("refresh_token")
        if not refresh_token:
            raise GmailAuthError("OAuth token expired and no refresh_token stored. Run: mail-radar auth")
        client_id, client_secret = _load_client_secret(self.cfg.client_secret_path)
        req_data = {
            "client_id": client_id,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if client_secret:
            req_data["client_secret"] = client_secret
        refreshed = _post_form(TOKEN_URI, req_data)
        self._token["access_token"] = refreshed["access_token"]
        self._token["expires_at"] = int(time.time()) + int(refreshed.get("expires_in", 3600)) - 60
        write_private_file(self.cfg.token_path, json.dumps(self._token, indent=2) + "\n")
        return str(self._token["access_token"])

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = urllib.parse.urlencode(params or {}, doseq=True)
        url = f"{GMAIL_API_BASE}{path}" + (f"?{query}" if query else "")
        for attempt in range(4):
            token = self._ensure_access_token()
            req = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
            except OSError:
                if attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise RuntimeError(f"Failed to fetch {url}")

    def get_profile(self) -> dict[str, Any]:
        return self._get_json("/profile")

    def list_message_ids(self, query: str, max_results: int = 500) -> list[str]:
        ids: list[str] = []
        page_token: str | None = None
        while len(ids) < max_results:
            page_size = min(100, max_results - len(ids))
            params: dict[str, Any] = {"q": query, "maxResults": page_size}
            if page_token:
                params["pageToken"] = page_token
            data = self._get_json("/messages", params)
            for item in data.get("messages") or []:
                ids.append(str(item["id"]))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return ids

    def list_history_message_ids(self, start_history_id: str) -> tuple[list[str], str]:
        """Return (new_message_ids, latest_history_id). Raises HTTPError(404) if history expired."""
        ids: set[str] = set()
        page_token: str | None = None
        latest_hid = start_history_id
        while True:
            params: dict[str, Any] = {
                "startHistoryId": start_history_id,
                "historyTypes": ["messageAdded"],
                "maxResults": 100,
            }
            if page_token:
                params["pageToken"] = page_token
            data = self._get_json("/history", params)
            if data.get("historyId"):
                latest_hid = str(data["historyId"])
            for entry in data.get("history") or []:
                for added in entry.get("messagesAdded") or []:
                    msg = added.get("message") or {}
                    if msg.get("id"):
                        ids.add(str(msg["id"]))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return sorted(ids), latest_hid

    def fetch_message(self, msg_id: str) -> EmailRecord:
        raw = self._get_json(f"/messages/{msg_id}", {"format": "full"})
        return parse_gmail_message(raw)
