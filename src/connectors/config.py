"""Central connector configuration for Dakota.

Credentials are read from environment variables (or a local .env file when
python-dotenv is installed). Secrets are never returned by the API.
"""
from __future__ import annotations

import os
from pathlib import Path

from src.security.config_guard import BASE_DIR, is_telegram_enabled, load_project_env

load_project_env()


def env(name: str, default: str = "") -> str:
    load_project_env()
    return os.getenv(name, default).strip()


def enabled(name: str) -> bool:
    return bool(env(name))


def telegram_bot_token() -> str:
    return env("TELEGRAM_BOT_TOKEN") or env("DAKOTA_BOT_TOKEN")


def public_status() -> dict[str, str]:
    return {
        "x": "configured_oauth" if enabled("X_BEARER_TOKEN") else "public_search",
        "reddit": (
            "configured"
            if env("REDDIT_CLIENT_ID") and env("REDDIT_CLIENT_SECRET")
            else "rss_fallback"
        ),
        "instagram": (
            "configured"
            if env("INSTAGRAM_ACCESS_TOKEN") and env("INSTAGRAM_USER_ID")
            else "missing_credentials"
        ),
        "telegram": (
            "disabled"
            if not is_telegram_enabled()
            else ("configured" if telegram_bot_token() else "missing_credentials")
        ),
        "whatsapp": (
            "configured"
            if env("WHATSAPP_ACCESS_TOKEN") and env("WHATSAPP_PHONE_NUMBER_ID")
            else "missing_credentials"
        ),
        "nse": "local_package_or_cached",
        "bse": "local_package_or_cached",
        "news": "gdelt_public",
    }
