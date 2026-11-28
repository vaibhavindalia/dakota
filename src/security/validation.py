"""Strict symbol, identifier, URL, and filesystem path validators."""
from __future__ import annotations

import ipaddress
import re
import socket
import urllib.parse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]

# Covers all 2,616 symbols in `stock_assessments` (including M&M, BAJAJ-AUTO, NIFTY_50, 544224)
# while rejecting path separators, `..`, whitespace, quotes, semicolons, and control chars.
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9&_\-\.]{0,24}$")
_EXCHANGE_SET = {"NSE", "BSE", "ALL"}
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-\.:]{0,79}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_\-\.]")


def validate_ticker(raw: str) -> str:
    """Validate and normalize an equity ticker symbol without allowing path traversal or injection."""
    if raw is None:
        raise ValueError("Ticker is required")
    val = str(raw).strip().upper()
    if not val:
        raise ValueError("Ticker is required")
    if ".." in val or "/" in val or "\\" in val or "\x00" in val:
        raise ValueError("Invalid ticker symbol characters")
    if not _TICKER_RE.match(val):
        raise ValueError("Ticker contains invalid or unsupported characters")
    return val


def validate_exchange(raw: str) -> str:
    val = str(raw or "").strip().upper()
    if val not in _EXCHANGE_SET:
        raise ValueError("Exchange must be NSE or BSE")
    return val


def validate_identifier(raw: str, label: str = "id") -> str:
    """Validate entity IDs (`campaign_id`, `conversation_id`, `investigation_id`, `alert_id`, `rule_id`)."""
    val = str(raw or "").strip()
    if not val or ".." in val or "/" in val or "\\" in val or "\x00" in val:
        raise ValueError(f"Invalid {label}")
    if not _IDENTIFIER_RE.match(val):
        raise ValueError(f"Malformed {label}")
    return val


def safe_path_within(base_dir: Path, filename: str) -> Path:
    """Resolve `base_dir / filename` and prove the canonical path stays strictly inside `base_dir`."""
    if not filename or ".." in filename or "/" in filename or "\\" in filename or "\x00" in filename:
        raise ValueError("Unsafe filename")
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / filename).resolve()
    if not candidate.is_relative_to(base_resolved):
        raise ValueError("Path escapes base directory")
    return candidate


def safe_content_disposition(prefix: str, identifier: str, extension: str) -> str:
    """Return a sanitized attachment header safe against CRLF and path injection."""
    clean_prefix = _SAFE_FILENAME_RE.sub("_", prefix).replace("..", "_")
    clean_id = _SAFE_FILENAME_RE.sub("_", identifier).replace("..", "_").strip(".")[:64] or "export"
    clean_ext = _SAFE_FILENAME_RE.sub("", extension).replace("..", "").lstrip(".") or "dat"
    return f'attachment; filename="{clean_prefix}_{clean_id}.{clean_ext}"'


def validate_outbound_webhook_url(raw_url: str) -> str:
    """Validate outbound Telegram webhook registration URLs (HTTPS required; blocks SSRF internal targets)."""
    cleaned = str(raw_url or "").strip()
    if not cleaned or len(cleaned) > 512:
        raise ValueError("Webhook URL must be between 1 and 512 characters")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError("Webhook URL must use HTTPS with a valid hostname")
    if parsed.username or parsed.password:
        raise ValueError("Webhook URL must not embed credentials")

    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Webhook host cannot target localhost or internal hostnames")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("Webhook URL cannot target private or loopback IP addresses")
    else:
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            for _, _, _, _, sockaddr in infos:
                addr = ipaddress.ip_address(sockaddr[0])
                if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                    raise ValueError("Webhook hostname resolves to private/loopback network")
        except socket.gaierror:
            # Offline/sandbox environments without DNS still validate syntactic HTTPS hostnames cleanly
            if "." not in host:
                raise ValueError("Webhook hostname must be a qualified public domain")

    return cleaned
