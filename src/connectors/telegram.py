"""Telegram Bot API connector for authorized tip ingestion."""
from __future__ import annotations

import hmac
from typing import Any

import requests

from src.connectors.config import env, is_telegram_enabled, telegram_bot_token
from src.security.redaction import redact_secrets
from src.security.validation import validate_outbound_webhook_url


def _url(method: str) -> str:
    token = telegram_bot_token()
    return f"https://api.telegram.org/bot{token}/{method}"


def verify_webhook_secret(header: str | None) -> bool:
    """Fail-closed constant-time verification for Telegram webhook updates."""
    if not is_telegram_enabled():
        return False
    expected = env("TELEGRAM_WEBHOOK_SECRET")
    if not expected or not header:
        return False
    return hmac.compare_digest(header.strip(), expected)


def send_message(chat_id: int | str, text: str, *, timeout: float = 8.0) -> dict[str, Any]:
    if not is_telegram_enabled():
        return {"status": "disabled", "error": "Telegram integration is disabled (TELEGRAM_ENABLED=false)"}

    token = telegram_bot_token()
    if not token:
        return {"status": "missing_credentials", "error": "TELEGRAM_BOT_TOKEN is not configured"}

    try:
        response = requests.post(
            _url("sendMessage"),
            json={"chat_id": chat_id, "text": text[:4096]},
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise RuntimeError(redact_secrets(f"Telegram API error: {exc}", extra_secrets=[token])) from None


def set_webhook(
    webhook_url: str,
    *,
    secret_token: str | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    if not is_telegram_enabled():
        return {"status": "disabled", "error": "Telegram integration is disabled (TELEGRAM_ENABLED=false)"}

    token = telegram_bot_token()
    if not token:
        return {"status": "missing_credentials", "error": "TELEGRAM_BOT_TOKEN is not configured"}

    secret = (secret_token or env("TELEGRAM_WEBHOOK_SECRET")).strip()
    if not secret:
        raise ValueError("TELEGRAM_WEBHOOK_SECRET must be set before registering a Telegram webhook")

    safe_url = validate_outbound_webhook_url(webhook_url)
    try:
        response = requests.post(
            _url("setWebhook"),
            json={"url": safe_url, "secret_token": secret},
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise RuntimeError(redact_secrets(f"Telegram setWebhook error: {exc}", extra_secrets=[token])) from None


def extract_tip_update(update: dict[str, Any]) -> dict[str, Any] | None:
    message = (
        update.get("message")
        or update.get("edited_message")
        or update.get("channel_post")
        or update.get("edited_channel_post")
        or update.get("business_message")
    )
    if not isinstance(message, dict):
        return None

    text = str(message.get("text") or message.get("caption") or "").strip()
    if not text:
        return None

    chat = message.get("chat") or {}
    return {
        "tip": text,
        "chat_id": chat.get("id"),
        "chat_type": chat.get("type"),
        "source": "telegram_bot",
    }
