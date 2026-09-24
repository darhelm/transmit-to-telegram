"""Configuration loaded from environment variables (see .env.example)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024
GIB = 1024 * MIB

# Telegram caps uploads at 4000 parts of 512 KiB = 2000 MiB; stay a little below it.
MAX_PART_SIZE_MB = 1990

DEFAULT_BLOCKED_EXTENSIONS = (
    "exe,msi,bat,cmd,com,scr,ps1,vbs,js,jse,wsf,jar,apk,dll,lnk,sh,hta,cpl,reg"
)


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_id: int
    api_id: int
    api_hash: str
    data_dir: Path
    part_size: int
    max_active_downloads: int
    default_down_bps: float
    default_up_bps: float
    stall_timeout: float
    metadata_timeout: float
    confirm_timeout: float
    cleanup_delay: float
    cancelled_keep: float
    history_downloads: int
    history_days: int
    search_url: str
    search_session_min: int
    history_searches: int
    blocked_extensions: frozenset[str]
    torrent_port: int
    safety_margin: int
    max_torrent_file_bytes: int = 5 * MIB

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ttt.sqlite3"

    @property
    def session_path(self) -> Path:
        return self.data_dir / "telegram.session"

    @property
    def downloads_dir(self) -> Path:
        return self.data_dir / "downloads"


def _required(env: Mapping[str, str], key: str) -> str:
    value = env.get(key, "").strip()
    if not value:
        raise ConfigError(f"{key} is required")
    return value


def _int(env: Mapping[str, str], key: str, default: int, *, lo: int, hi: int) -> int:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from None
    if not lo <= value <= hi:
        raise ConfigError(f"{key} must be between {lo} and {hi}, got {value}")
    return value


def _float(env: Mapping[str, str], key: str, default: float, *, lo: float) -> float:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from None
    if value < lo:
        raise ConfigError(f"{key} must be >= {lo}, got {value}")
    return value


def parse_extensions(raw: str) -> frozenset[str]:
    return frozenset(
        "." + ext.strip().lower().lstrip(".") for ext in raw.split(",") if ext.strip()
    )


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    try:
        admin_id = int(_required(env, "ADMIN_ID"))
        api_id = int(_required(env, "API_ID"))
    except ValueError:
        raise ConfigError("ADMIN_ID and API_ID must be integers") from None

    search_url = env.get("SEARCH_URL", "http://search:8080").strip().rstrip("/")
    if not search_url.startswith(("http://", "https://")):
        raise ConfigError("SEARCH_URL must be an http(s) URL")

    return Config(
        bot_token=_required(env, "BOT_TOKEN"),
        admin_id=admin_id,
        api_id=api_id,
        api_hash=_required(env, "API_HASH"),
        data_dir=Path(env.get("DATA_DIR", "/data")),
        part_size=_int(env, "PART_SIZE_MB", 1950, lo=1, hi=MAX_PART_SIZE_MB) * MIB,
        max_active_downloads=_int(env, "MAX_ACTIVE_DOWNLOADS", 3, lo=1, hi=50),
        default_down_bps=_float(env, "DEFAULT_SPEED_MBPS", 5.0, lo=0.01) * MIB,
        default_up_bps=_float(env, "DEFAULT_UPLOAD_MBPS", 10.0, lo=0.01) * MIB,
        stall_timeout=_int(env, "STALL_TIMEOUT_MIN", 15, lo=1, hi=24 * 60) * 60.0,
        metadata_timeout=_int(env, "METADATA_TIMEOUT_SEC", 120, lo=10, hi=3600),
        confirm_timeout=_int(env, "CONFIRM_TIMEOUT_SEC", 300, lo=30, hi=3600),
        cleanup_delay=_int(env, "CLEANUP_DELAY_SEC", 60, lo=10, hi=3600),
        cancelled_keep=_int(env, "CANCELLED_KEEP_SEC", 300, lo=10, hi=24 * 3600),
        history_downloads=_int(env, "HISTORY_DOWNLOADS", 50, lo=1, hi=1000),
        history_days=_int(env, "HISTORY_DAYS", 30, lo=1, hi=3650),
        search_url=search_url,
        search_session_min=_int(env, "SEARCH_SESSION_MIN", 10, lo=1, hi=24 * 60),
        history_searches=_int(env, "HISTORY_SEARCHES", 20, lo=1, hi=500),
        blocked_extensions=parse_extensions(
            env.get("BLOCKED_EXTENSIONS", DEFAULT_BLOCKED_EXTENSIONS)
        ),
        torrent_port=_int(env, "TORRENT_PORT", 6881, lo=1024, hi=65535),
        safety_margin=_int(env, "DISK_SAFETY_MARGIN_MB", 1024, lo=0, hi=10**7) * MIB,
    )
