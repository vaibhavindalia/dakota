"""Meta WhatsApp Cloud API webhook helpers."""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

import requests

from src.connectors.config import env
from src.security.redaction import redact_secrets


def verify_signature(raw_body: bytes, header: str | None) -> bool:
    """Fail-closed Meta X-Hub-Signature-256 verification."""
    secret = env("WHATSAPP_APP_SECRET")
    if not secret:
        return False
    if not header or not header.startswith("sha256="):
        return False
    supplied = header.split("=", 1)[1].strip().lower()
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest().lower()
    return hmac.compare_digest(supplied, expected)


def verify_webhook(mode: str, token: str, challenge: str) -> str | None:
    """Fail-closed constant-time webhook challenge verification."""
    expected = env("WHATSAPP_VERIFY_TOKEN")
    if mode != "subscribe" or not expected or not token:
        return None
    if not hmac.compare_digest(token.strip(), expected):
        return None
    return challenge


def send_text(to: str, text: str, *, timeout: float = 10.0) -> dict[str, Any]:
    access_token = env("WHATSAPP_ACCESS_TOKEN")
    phone_number_id = env("WHATSAPP_PHONE_NUMBER_ID")
    version = (env("META_GRAPH_VERSION") or "v21.0").strip().lstrip("/")
    if not version.startswith("v"):
        version = f"v{version}"

    if not access_token or not phone_number_id:
        return {
            "status": "missing_credentials",
            "error": "Set WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID in .env",
        }

    try:
        response = requests.post(
            f"https://graph.facebook.com/{version}/{phone_number_id}/messages",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={
                "messaging_product": "whatsapp",
                "to": to,
                "type": "text",
                "text": {"body": text[:4096]},
            },
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise RuntimeError(redact_secrets(f"WhatsApp API error: {exc}", extra_secrets=[access_token])) from None


def extract_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for message in value.get("messages") or []:
                if message.get("type") != "text":
                    continue
                text = str((message.get("text") or {}).get("body") or "").strip()
                sender = str(message.get("from") or "")
                if text:
                    messages.append({"tip": text, "sender": sender})
    return messages
