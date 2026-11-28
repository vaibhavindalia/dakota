"""Authoritative configuration loader, security flag parser, and non-secret validator."""
from __future__ import annotations

import logging
import os
import secrets
import threading
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover
    load_dotenv = None

logger = logging.getLogger("dakota.security.config")

BASE_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BASE_DIR / ".env"

_ENV_LOADED = False
_TOKEN_LOCK = threading.Lock()
_EPHEMERAL_API_TOKEN: str | None = None
_EPHEMERAL_ADMIN_TOKEN: str | None = None
_WARNED_MISSING: set[str] = set()


def load_project_env(force: bool = False) -> None:
    """Load root `.env` with `override=False` so explicit process/test env vars always win."""
    global _ENV_LOADED
    if _ENV_LOADED and not force:
        return
    if load_dotenv is not None and ENV_FILE.exists():
        load_dotenv(ENV_FILE, override=False)
    _ENV_LOADED = True


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def is_telegram_enabled() -> bool:
    """Authoritative master switch for all Telegram listeners, bots, webhooks, and notifiers."""
    load_project_env()
    return _parse_bool(os.getenv("TELEGRAM_ENABLED"), default=False)


def get_bind_host() -> str:
    load_project_env()
    host = (os.getenv("DAKOTA_BIND_HOST") or "127.0.0.1").strip()
    return host or "127.0.0.1"


def is_reload_enabled() -> bool:
    load_project_env()
    return _parse_bool(os.getenv("DAKOTA_RELOAD"), default=False)


def get_trusted_origins() -> list[str]:
    """Return explicit trusted CORS origins (never allows wildcard `*` with credentials)."""
    load_project_env()
    raw = os.getenv(
        "DAKOTA_TRUSTED_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    )
    origins: list[str] = []
    for item in raw.split(","):
        cleaned = item.strip().rstrip("/")
        if not cleaned or cleaned == "*":
            continue
        if cleaned not in origins:
            origins.append(cleaned)
    return origins or ["http://localhost:3000", "http://127.0.0.1:3000"]


def get_max_body_bytes() -> int:
    load_project_env()
    raw = os.getenv("DAKOTA_MAX_BODY_BYTES", "").strip()
    try:
        val = int(raw) if raw else 2 * 1024 * 1024
        return max(16 * 1024, min(val, 25 * 1024 * 1024))
    except ValueError:
        return 2 * 1024 * 1024


def get_request_timeout_seconds() -> float:
    load_project_env()
    raw = os.getenv("DAKOTA_REQUEST_TIMEOUT_SECONDS", "").strip()
    try:
        val = float(raw) if raw else 60.0
        return max(5.0, min(val, 600.0))
    except ValueError:
        return 60.0


def is_rate_limit_enabled() -> bool:
    load_project_env()
    return _parse_bool(os.getenv("DAKOTA_RATE_LIMIT_ENABLED"), default=True)


def get_api_token() -> str:
    """Return configured `DAKOTA_API_TOKEN` or a CSPRNG process-ephemeral token (never hardcoded)."""
    global _EPHEMERAL_API_TOKEN
    load_project_env()
    configured = (os.getenv("DAKOTA_API_TOKEN") or "").strip()
    if configured:
        return configured
    with _TOKEN_LOCK:
        if _EPHEMERAL_API_TOKEN is None:
            _EPHEMERAL_API_TOKEN = secrets.token_urlsafe(32)
            if "DAKOTA_API_TOKEN" not in _WARNED_MISSING:
                _WARNED_MISSING.add("DAKOTA_API_TOKEN")
                logger.warning(
                    "DAKOTA_API_TOKEN is not set; generated an ephemeral in-memory API token for this process."
                )
        return _EPHEMERAL_API_TOKEN


def get_admin_token() -> str:
    """Return configured `DAKOTA_ADMIN_TOKEN` or a CSPRNG process-ephemeral admin token."""
    global _EPHEMERAL_ADMIN_TOKEN
    load_project_env()
    configured = (os.getenv("DAKOTA_ADMIN_TOKEN") or "").strip()
    if configured:
        return configured
    with _TOKEN_LOCK:
        if _EPHEMERAL_ADMIN_TOKEN is None:
            _EPHEMERAL_ADMIN_TOKEN = secrets.token_urlsafe(32)
            if "DAKOTA_ADMIN_TOKEN" not in _WARNED_MISSING:
                _WARNED_MISSING.add("DAKOTA_ADMIN_TOKEN")
                logger.warning(
                    "DAKOTA_ADMIN_TOKEN is not set; generated an ephemeral in-memory admin token for this process."
                )
        return _EPHEMERAL_ADMIN_TOKEN


def validate_configuration() -> dict[str, Any]:
    """Validate runtime security configuration without printing or returning any secret values."""
    load_project_env()
    tg_enabled = is_telegram_enabled()
    has_api_token = bool((os.getenv("DAKOTA_API_TOKEN") or "").strip())
    has_admin_token = bool((os.getenv("DAKOTA_ADMIN_TOKEN") or "").strip())

    missing_required: list[str] = []
    missing_recommended: list[str] = []

    if not has_api_token:
        missing_recommended.append("DAKOTA_API_TOKEN")
    if not has_admin_token:
        missing_recommended.append("DAKOTA_ADMIN_TOKEN")

    if tg_enabled:
        if not (os.getenv("TELEGRAM_WEBHOOK_SECRET") or "").strip():
            missing_recommended.append("TELEGRAM_WEBHOOK_SECRET")
        if not (
            (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
            or (os.getenv("DAKOTA_BOT_TOKEN") or "").strip()
        ):
            missing_recommended.append("TELEGRAM_BOT_TOKEN")

    nested_env = BASE_DIR / "market system dacota" / ".env"
    cookies_file = BASE_DIR / "data" / "raw" / "nse" / "cookies.txt"
    tg_session = BASE_DIR / "data" / "telegram" / "dakota_reader.session"
    nested_tg_session = BASE_DIR / "market system dacota" / "data" / "telegram" / "dakota_reader.session"

    warnings: list[str] = []
    bind_host = get_bind_host()
    if bind_host == "0.0.0.0":
        warnings.append("DAKOTA_BIND_HOST is set to 0.0.0.0 (network-exposed). Use 127.0.0.1 for local operation.")
    if is_reload_enabled():
        warnings.append("DAKOTA_RELOAD is enabled. Disable reload in non-dev execution.")
    if nested_env.exists():
        warnings.append("Duplicate legacy .env detected under nested 'market system dacota/' folder.")
    if cookies_file.exists():
        warnings.append("Legacy NSE cookies file exists in data/raw/nse/cookies.txt (review rotation checklist).")
    if tg_session.exists() or nested_tg_session.exists():
        warnings.append("Telethon session artifact exists on disk (revoke before git history purge).")

    return {
        "env_file_present": ENV_FILE.exists(),
        "bind_host": bind_host,
        "reload_enabled": is_reload_enabled(),
        "trusted_origins": get_trusted_origins(),
        "telegram_enabled": tg_enabled,
        "rate_limit_enabled": is_rate_limit_enabled(),
        "max_body_bytes": get_max_body_bytes(),
        "request_timeout_seconds": get_request_timeout_seconds(),
        "api_token_configured": has_api_token,
        "admin_token_configured": has_admin_token,
        "missing_required": missing_required,
        "missing_recommended": missing_recommended,
        "warnings": warnings,
    }


if __name__ == "__main__":  # pragma: no cover
    import json

    summary = validate_configuration()
    print(json.dumps(summary, indent=2))
