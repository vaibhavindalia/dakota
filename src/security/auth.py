"""API authentication, role authorization, and webhook replay protection."""
from __future__ import annotations

import hmac
import threading
import time
from collections import OrderedDict

from fastapi import HTTPException, Request

from .config_guard import get_admin_token, get_api_token


def _extract_bearer_or_header(request: Request) -> tuple[str | None, str | None]:
    auth_header = (request.headers.get("authorization") or "").strip()
    bearer_tok: str | None = None
    if auth_header.lower().startswith("bearer "):
        bearer_tok = auth_header[7:].strip()
    api_tok = (request.headers.get("x-dakota-token") or "").strip() or bearer_tok
    admin_tok = (request.headers.get("x-dakota-admin-token") or "").strip() or None
    return api_tok, admin_tok


async def require_api_auth(request: Request) -> str:
    """Require valid `Authorization: Bearer <token>`, `X-Dakota-Token`, or valid admin credential."""
    supplied_api, supplied_admin = _extract_bearer_or_header(request)
    expected_api = get_api_token()
    expected_admin = get_admin_token()

    if supplied_api and hmac.compare_digest(supplied_api, expected_api):
        return "user"
    if supplied_api and hmac.compare_digest(supplied_api, expected_admin):
        return "admin"
    if supplied_admin and hmac.compare_digest(supplied_admin, expected_admin):
        return "admin"

    raise HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_admin_auth(request: Request) -> str:
    """Require authentication (401 if missing/invalid) PLUS admin authorization (403 if non-admin)."""
    role = await require_api_auth(request)
    if role == "admin":
        return "admin"

    _, supplied_admin = _extract_bearer_or_header(request)
    expected_admin = get_admin_token()
    if supplied_admin and hmac.compare_digest(supplied_admin, expected_admin):
        return "admin"

    raise HTTPException(
        status_code=403,
        detail="Admin authorization required for this operation",
    )


class ReplayProtectionCache:
    """Thread-safe bounded TTL cache rejecting replayed webhook updates/events."""

    def __init__(self, ttl_seconds: int = 3600, max_entries: int = 10000) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, float] = OrderedDict()

    def check_and_record(self, namespace: str, event_id: str | int | None) -> bool:
        """Return True if event is fresh (and record it); return False if replayed within TTL."""
        if event_id is None or str(event_id).strip() == "":
            return True
        key = f"{namespace}:{str(event_id).strip()}"
        now = time.monotonic()
        cutoff = now - self.ttl_seconds

        with self._lock:
            while self._entries:
                oldest_k, oldest_ts = next(iter(self._entries.items()))
                if oldest_ts < cutoff or len(self._entries) >= self.max_entries:
                    self._entries.pop(oldest_k, None)
                else:
                    break

            if key in self._entries:
                return False

            self._entries[key] = now
            self._entries.move_to_end(key)
            return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


replay_cache = ReplayProtectionCache()
