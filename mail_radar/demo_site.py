"""Build the static, zero-backend interactive demo site (Vercel-ready)."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

from mail_radar.analyzers import analyze_unanalyzed_emails, compute_unsubscribe_candidates
from mail_radar.config import Config
from mail_radar.db import Database
from mail_radar.demo import seed_demo_emails
from mail_radar.llm import create_extractor
from mail_radar.report import build_dashboard_data
from mail_radar.server import WEB_DIR

DEMO_VERCEL_JSON = {
    "$schema": "https://openapi.vercel.sh/vercel.json",
    "cleanUrls": True,
    "headers": [
        {
            "source": "/(.*)",
            "headers": [
                {
                    "key": "Content-Security-Policy",
                    "value": (
                        "default-src 'self'; script-src 'self'; style-src 'self'; "
                        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
                        "object-src 'none'; base-uri 'none'; form-action 'self'; "
                        "frame-ancestors 'none'; upgrade-insecure-requests"
                    ),
                },
                {
                    "key": "Strict-Transport-Security",
                    "value": "max-age=63072000; includeSubDomains",
                },
                {"key": "X-Content-Type-Options", "value": "nosniff"},
                {"key": "X-Frame-Options", "value": "DENY"},
                {"key": "Referrer-Policy", "value": "strict-origin-when-cross-origin"},
                {
                    "key": "Permissions-Policy",
                    "value": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
                },
                {"key": "Cross-Origin-Opener-Policy", "value": "same-origin"},
            ],
        }
    ],
}


def generate_demo_payload(*, backend: str = "heuristic", model: str = "") -> dict:
    """Run the full pipeline on synthetic emails in an isolated temp DB and return JSON state."""
    with tempfile.TemporaryDirectory(prefix="mail-radar-demo-build-") as tmp:
        cfg = Config(data_dir=tmp, llm_backend=backend)
        if model:
            cfg.llm_model = model
        with Database(cfg.db_path) as db:
            seed_demo_emails(db)
            extractor = create_extractor(cfg)
            analyze_unanalyzed_emails(db, cfg, extractor)
            unsub = compute_unsubscribe_candidates(db, cfg)
            return build_dashboard_data(db, cfg, unsub, mode="demo")


def build_static_demo_site(
    out_dir: Path,
    *,
    backend: str = "heuristic",
    model: str = "",
) -> Path:
    """Write index.html, styles.css, app.js, demo-data.json, and vercel.json into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = generate_demo_payload(backend=backend, model=model)

    for fname in ("index.html", "styles.css", "app.js"):
        shutil.copyfile(WEB_DIR / fname, out_dir / fname)

    (out_dir / "demo-data.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "vercel.json").write_text(
        json.dumps(DEMO_VERCEL_JSON, indent=2) + "\n", encoding="utf-8"
    )
    return out_dir / "index.html"


def build_single_file_demo_html(
    out_file: Path,
    *,
    backend: str = "heuristic",
    model: str = "",
) -> Path:
    """Emit a self-contained single-file HTML demo (for offline viewing / inline preview)."""
    payload = generate_demo_payload(backend=backend, model=model)
    html_src = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    css_src = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    js_src = (WEB_DIR / "app.js").read_text(encoding="utf-8")

    # Escape </script> defensively inside embedded JSON
    safe_json = json.dumps(payload).replace("</", "<\\/")
    embedded = f'<script type="application/json" id="embedded-radar-data">{safe_json}</script>'

    out_html = re.sub(
        r'<link[^>]+href=["\'](?:\./)?styles\.css["\'][^>]*>',
        lambda _: f"<style>\n{css_src}\n</style>",
        html_src,
    )
    out_html = re.sub(
        r'<script[^>]+src=["\'](?:\./)?app\.js["\'][^>]*></script>',
        lambda _: f'{embedded}\n<script type="module">\n{js_src}\n</script>',
        out_html,
    )
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(out_html, encoding="utf-8")
    return out_file
