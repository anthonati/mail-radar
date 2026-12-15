"""Configuration and secure local storage paths for mail-radar."""

from __future__ import annotations

import json
import os
import shlex
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DEFAULT_HOME = Path.home() / ".mail-radar"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


@dataclass
class Config:
    data_dir: str = str(DEFAULT_HOME)
    backfill_months: int = 4
    receipt_backfill_months: int = 14
    max_backfill_messages: int = 1500
    max_receipt_messages: int = 400
    llm_backend: str = "claude"  # claude | agy | codex | heuristic | mock
    llm_model: str = "haiku"
    llm_batch_size: int = 10
    llm_timeout_seconds: int = 90
    min_unsub_messages: int = 3
    min_unsub_unread_ratio: float = 0.65
    price_hike_min_pct: float = 3.0
    price_hike_min_cents: int = 100
    renewal_lookahead_days: int = 45
    deadline_lookahead_days: int = 60
    schedule_weekday: int = 0  # 0 = Sunday (launchd Weekday)
    schedule_hour: int = 9
    schedule_minute: int = 0
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @property
    def home_path(self) -> Path:
        return Path(self.data_dir).expanduser()

    @property
    def db_path(self) -> Path:
        return self.home_path / "mail_radar.db"

    @property
    def client_secret_path(self) -> Path:
        return self.home_path / "client_secret.json"

    @property
    def token_path(self) -> Path:
        return self.home_path / "token.json"

    @property
    def config_path(self) -> Path:
        return self.home_path / "config.json"

    @property
    def reports_dir(self) -> Path:
        return self.home_path / "reports"


def ensure_private_dir(path: Path) -> Path:
    """Create directory with owner-only permissions (0700)."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def write_private_file(path: Path, content: str) -> None:
    """Atomically write a sensitive file with 0600 permissions."""
    ensure_private_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def load_config(data_dir: str | Path | None = None) -> Config:
    """Load config from <data_dir>/config.json overlaid on defaults."""
    resolved_dir = Path(
        data_dir or os.environ.get("MAIL_RADAR_HOME") or DEFAULT_HOME
    ).expanduser()
    cfg = Config(data_dir=str(resolved_dir))
    if cfg.config_path.exists():
        try:
            raw: dict[str, Any] = json.loads(cfg.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        valid_fields = set(asdict(cfg).keys())
        for k, v in raw.items():
            if k in valid_fields and k != "data_dir":
                setattr(cfg, k, v)
    return cfg


def save_config(cfg: Config) -> Path:
    ensure_private_dir(cfg.home_path)
    data = asdict(cfg)
    data.pop("data_dir", None)
    write_private_file(cfg.config_path, json.dumps(data, indent=2) + "\n")
    return cfg.config_path


def _parse_kv_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            try:
                v = shlex.split(v)[0] if v else ""
            except ValueError:
                pass
            out[k.strip()] = v
    except OSError:
        pass
    return out


def resolve_telegram_credentials(cfg: Config) -> tuple[str, str]:
    """Return (bot_token, chat_id) from env, config.json, or ~/.agentkit/config."""
    token = (
        os.environ.get("MAIL_RADAR_TELEGRAM_BOT_TOKEN")
        or os.environ.get("TELEGRAM_BOT_TOKEN")
        or cfg.telegram_bot_token
    )
    chat_id = (
        os.environ.get("MAIL_RADAR_TELEGRAM_CHAT_ID")
        or os.environ.get("TELEGRAM_CHAT_ID")
        or cfg.telegram_chat_id
    )
    if not (token and chat_id):
        agentkit_cfg = _parse_kv_file(
            Path(os.environ.get("AGENTKIT_CONFIG", str(Path.home() / ".agentkit" / "config")))
        )
        token = token or agentkit_cfg.get("TELEGRAM_BOT_TOKEN", "")
        chat_id = chat_id or agentkit_cfg.get("TELEGRAM_CHAT_ID", "")
    return token.strip(), chat_id.strip()
