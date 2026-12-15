"""macOS launchd weekly schedule generator and installer."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

from mail_radar.config import Config, ensure_private_dir

LAUNCHD_LABEL = "com.mail-radar.weekly"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def build_launchd_plist(
    cfg: Config,
    *,
    repo_root: Path | None = None,
    send_telegram: bool = True,
) -> dict[str, Any]:
    root = repo_root or Path(__file__).resolve().parent.parent
    logs_dir = cfg.home_path / "logs"
    ensure_private_dir(logs_dir)

    args = [sys.executable, "-m", "mail_radar", "--data-dir", str(cfg.home_path), "run"]
    if send_telegram:
        args.append("--send-telegram")

    home = str(Path.home())
    env_path = f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": args,
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {
            "PATH": env_path,
            "PYTHONPATH": str(root),
            "MAIL_RADAR_HOME": str(cfg.home_path),
        },
        "StartCalendarInterval": {
            "Weekday": int(cfg.schedule_weekday),
            "Hour": int(cfg.schedule_hour),
            "Minute": int(cfg.schedule_minute),
        },
        "StandardOutPath": str(logs_dir / "weekly.log"),
        "StandardErrorPath": str(logs_dir / "weekly.err.log"),
        "RunAtLoad": False,
    }


def render_plist_xml(cfg: Config, *, send_telegram: bool = True) -> str:
    payload = build_launchd_plist(cfg, send_telegram=send_telegram)
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML).decode("utf-8")


def install_schedule(cfg: Config, *, send_telegram: bool = True) -> Path:
    target = plist_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    xml_data = render_plist_xml(cfg, send_telegram=send_telegram)
    target.write_text(xml_data, encoding="utf-8")

    uid = str(os.getuid())
    subprocess.run(
        ["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"],
        capture_output=True,
        check=False,
    )
    proc = subprocess.run(
        ["launchctl", "bootstrap", f"gui/{uid}", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {(proc.stderr or proc.stdout).strip()}")
    return target


def uninstall_schedule() -> bool:
    target = plist_path()
    uid = str(os.getuid())
    subprocess.run(
        ["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"],
        capture_output=True,
        check=False,
    )
    if target.exists():
        target.unlink()
        return True
    return False
