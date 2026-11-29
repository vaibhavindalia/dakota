"""API authentication, role authorization, and webhook replay protection."""
from __future__ import annotations

import hmac
import os
import threading
import time
from collections import OrderedDict

from fastapi import Depends, HTTPException, Request

from .config_guard import get_admin_token, get_api_token


def _get_scoped_user_tokens() -> list[tuple[str, str]]:
    """Parse optional `DAKOTA_USER_TOKENS` (`token:owner_id,...`) for multi-user isolation."""
    raw = os.getenv("DAKOTA_USER_TOKENS", "").strip()
    if not raw:
        return []
    pairs: list[tuple[str, str]] = []
    for entry in raw.split(","):
        part = entry.strip()
        if ":" not in part:
            continue
        tok, owner = part.split(":", 1)
        tok = tok.strip()
        owner = owner.strip()
        if tok and owner:
            pairs.append((tok, owner))
    return pairs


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

    if supplied_api:
        for scoped_tok, owner_id in _get_scoped_user_tokens():
            if hmac.compare_digest(supplied_api, scoped_tok):
                request.state.auth_owner_id = owner_id
                return "user"
        if hmac.compare_digest(supplied_api, expected_api):
            request.state.auth_owner_id = "default"
            return "user"
        if hmac.compare_digest(supplied_api, expected_admin):
            request.state.auth_owner_id = "default"
            return "admin"
    if supplied_admin and hmac.compare_digest(supplied_admin, expected_admin):
        request.state.auth_owner_id = "default"
        return "admin"

    raise HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_authenticated_owner(
    request: Request,
    _role: str = Depends(require_api_auth),
) -> str:
    """Return the authenticated principal owner_id bound to the verified token."""
    return str(getattr(request.state, "auth_owner_id", "default") or "default")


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
