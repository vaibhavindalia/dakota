"""Centralized secret redaction, filesystem path scrubbing, and safe exception messaging."""
from __future__ import annotations

import logging
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger("dakota.security.redaction")

BASE_DIR = Path(__file__).resolve().parents[2]

_ENV_SECRET_KEYS = (
    "DAKOTA_API_TOKEN",
    "DAKOTA_ADMIN_TOKEN",
    "X_BEARER_TOKEN",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "MESH_API_KEY",
    "XAI_API_KEY",
    "GROK_API_KEY",
    "GROQ_API_KEY",
    "INSTAGRAM_ACCESS_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "DAKOTA_BOT_TOKEN",
    "TELEGRAM_WEBHOOK_SECRET",
    "TELEGRAM_API_HASH",
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
    "REDDIT_CLIENT_SECRET",
    "APIFY_API_TOKEN",
    "STOCKTWITS_PASSWORD",
)

_TOKEN_PATTERNS = (
    re.compile(r"(Authorization\s*:\s*Bearer\s+)[^\s,;\"']+", re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"([?&]access_token=)[^&\s\"']+", re.IGNORECASE),
    re.compile(r"(access_token\s*[=:]\s*)[^\s&,;\"']+", re.IGNORECASE),
    re.compile(r"(https?://api\.telegram\.org/bot)[0-9]{5,}:[A-Za-z0-9_\-]{10,}", re.IGNORECASE),
    re.compile(r"\bbot[0-9]{5,}:[A-Za-z0-9_\-]{15,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\b(sk-|gsk_|xai-)[0-9A-Za-z_\-]{15,}\b"),
    re.compile(r"(X-Dakota-(?:Admin-)?Token\s*:\s*)[^\s,;\"']+", re.IGNORECASE),
    re.compile(r"(X-Telegram-Bot-Api-Secret-Token\s*:\s*)[^\s,;\"']+", re.IGNORECASE),
)

_WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\r\n]*")
_POSIX_USER_PATH_RE = re.compile(r"/(?:home|Users)/[^\s:;\"']+")


def _active_secret_values(extra_secrets: Iterable[str] = ()) -> list[str]:
    vals: list[str] = []
    for key in _ENV_SECRET_KEYS:
        val = (os.getenv(key) or "").strip()
        if len(val) >= 6:
            vals.append(val)
            quoted = urllib.parse.quote(val, safe="")
            if quoted and quoted != val:
                vals.append(quoted)
    for extra in extra_secrets:
        s = (extra or "").strip()
        if len(s) >= 6:
            vals.append(s)
            quoted = urllib.parse.quote(s, safe="")
            if quoted and quoted != s:
                vals.append(quoted)
    # Longest first prevents partial substring remnants
    return sorted(set(vals), key=len, reverse=True)


def redact_secrets(value: Any, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub exact secret env values and common token formats from any message."""
    if value is None:
        return ""
    text = str(value)
    for sec in _active_secret_values(extra_secrets):
        text = text.replace(sec, "[REDACTED]")
    for idx, pat in enumerate(_TOKEN_PATTERNS):
        if idx in (0, 1, 2, 3, 4, 8, 9):
            text = pat.sub(r"\1[REDACTED]", text)
        else:
            text = pat.sub("[REDACTED]", text)
    return text


def redact_filesystem_paths(text: str) -> str:
    """Replace internal machine/repo directory prefixes so error responses do not expose host layout."""
    if not text:
        return ""
    root_str = str(BASE_DIR)
    scrubbed = text.replace(root_str, "[DAKOTA_ROOT]")
    scrubbed = scrubbed.replace(root_str.replace("\\", "/"), "[DAKOTA_ROOT]")
    scrubbed = _WINDOWS_PATH_RE.sub("[INTERNAL_PATH]", scrubbed)
    scrubbed = _POSIX_USER_PATH_RE.sub("[INTERNAL_PATH]", scrubbed)
    return scrubbed


def safe_error_detail(
    exc: Exception,
    public_msg: str = "Request could not be completed safely.",
    *,
    context: str = "",
) -> str:
    """Log redacted server error diagnostics while returning an internal-detail-free message to clients."""
    clean_exc = redact_secrets(f"{type(exc).__name__}: {exc}")
    if context:
        logger.warning("%s failed (%s)", context, clean_exc)
    else:
        logger.warning("Handled error (%s)", clean_exc)
    return public_msg


class SecretRedactingFilter(logging.Filter):
    """Logging filter that strips secrets from log messages and args before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_secrets(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


def install_log_redaction() -> None:
    """Ensure the root logger attaches a single `SecretRedactingFilter` across handlers."""
    root = logging.getLogger()
    for flt in root.filters:
        if isinstance(flt, SecretRedactingFilter):
            break
    else:
        root.addFilter(SecretRedactingFilter())

    for handler in root.handlers:
        if not any(isinstance(f, SecretRedactingFilter) for f in handler.filters):
            handler.addFilter(SecretRedactingFilter())
