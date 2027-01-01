"""Environment-driven runtime configuration for CellHub."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv_if_present() -> None:
    """Load simple KEY=VALUE pairs from a local .env file without overriding existing env vars."""
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"):
        if not candidate.is_file():
            continue
        for raw_line in candidate.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
        break


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw, 0)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return float(raw)


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    password: str
    secret_key: str
    db_path: Path
    static_dir: Path | None
    usb_vid: int
    usb_pid: int
    usb_intf_audio: int
    usb_intf_main: int
    usb_intf_aux: int
    usb_scan_interval: float
    poll_interval: float
    log_level: str

    @classmethod
    def from_env(cls) -> "Settings":
        _load_dotenv_if_present()
        db_path = Path(os.environ.get("CELLHUB_DB_PATH", "/app/data/cellhub.db")).expanduser()
        static_env = os.environ.get("CELLHUB_STATIC_DIR", "").strip()
        static_dir: Path | None = None
        if static_env:
            static_dir = Path(static_env).expanduser()
        else:
            for candidate in (
                Path("/app/static"),
                Path(__file__).resolve().parents[2] / "frontend" / "dist",
            ):
                if candidate.is_dir():
                    static_dir = candidate
                    break

        return cls(
            host=os.environ.get("CELLHUB_HOST", "0.0.0.0"),
            port=_env_int("CELLHUB_PORT", 8000),
            password=os.environ.get("CELLHUB_PASSWORD", ""),
            secret_key=os.environ.get("CELLHUB_SECRET_KEY", ""),
            db_path=db_path,
            static_dir=static_dir,
            usb_vid=_env_int("CELLHUB_USB_VID", 0x2C7C),
            usb_pid=_env_int("CELLHUB_USB_PID", 0x0125),
            usb_intf_audio=_env_int("CELLHUB_USB_INTF_AUDIO", 1),
            usb_intf_main=_env_int("CELLHUB_USB_INTF_MAIN", 2),
            usb_intf_aux=_env_int("CELLHUB_USB_INTF_AUX", 3),
            usb_scan_interval=max(1.0, _env_float("CELLHUB_USB_SCAN_INTERVAL", 3.0)),
            poll_interval=max(5.0, _env_float("CELLHUB_POLL_INTERVAL", 20.0)),
            log_level=os.environ.get("CELLHUB_LOG_LEVEL", "INFO").upper(),
        )
