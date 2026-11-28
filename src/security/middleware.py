"""Pure ASGI middleware for request size limits, sliding-window rate limiting, and timeouts."""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections import deque
from typing import Any, Awaitable, Callable

from .config_guard import (
    get_max_body_bytes,
    get_request_timeout_seconds,
    is_rate_limit_enabled,
)

ASGIApp = Callable[[dict[str, Any], Callable[[], Awaitable[dict[str, Any]]], Callable[[dict[str, Any]], Awaitable[None]]], Awaitable[None]]


async def _send_json_error(send: Callable[[dict[str, Any]], Awaitable[None]], status: int, detail: str, headers: list[tuple[bytes, bytes]] | None = None) -> None:
    payload = json.dumps({"detail": detail}).encode("utf-8")
    resp_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode("ascii")),
    ]
    if headers:
        resp_headers.extend(headers)
    await send({"type": "http.response.start", "status": status, "headers": resp_headers})
    await send({"type": "http.response.body", "body": payload})


class _PayloadTooLargeError(Exception):
    pass


class RequestSizeLimitMiddleware:
    """Enforce maximum HTTP request body bytes across both Content-Length and chunked streams."""

    def __init__(self, app: ASGIApp, max_body_bytes: int | None = None) -> None:
        self.app = app
        self.explicit_max = max_body_bytes

    async def __call__(self, scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]], send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        limit = self.explicit_max if self.explicit_max is not None else get_max_body_bytes()
        for k, v in scope.get("headers") or []:
            if k.lower() == b"content-length":
                try:
                    if int(v.decode("ascii")) > limit:
                        await _send_json_error(send, 413, f"Request body exceeds limit ({limit} bytes)")
                        return
                except ValueError:
                    await _send_json_error(send, 400, "Invalid Content-Length header")
                    return

        received_total = 0

        async def limited_receive() -> dict[str, Any]:
            nonlocal received_total
            msg = await receive()
            if msg.get("type") == "http.request":
                chunk = msg.get("body") or b""
                received_total += len(chunk)
                if received_total > limit:
                    raise _PayloadTooLargeError()
            return msg

        started = False

        async def tracked_send(msg: dict[str, Any]) -> None:
            nonlocal started
            if msg.get("type") == "http.response.start":
                started = True
            await send(msg)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _PayloadTooLargeError:
            if not started:
                await _send_json_error(send, 413, f"Request body exceeds limit ({limit} bytes)")


class SlidingWindowRateLimitMiddleware:
    """Thread-safe per-IP sliding-window rate limiter with separate heavy-AI & webhook buckets."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = {}

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def _bucket_and_limit(self, path: str, method: str) -> tuple[str, int, int]:
        default_raw = os.getenv("DAKOTA_RATE_LIMIT_DEFAULT") or os.getenv("DAKOTA_RATE_LIMIT_PER_MIN") or "240"
        default_limit = int(default_raw)
        inference_limit = int(os.getenv("DAKOTA_RATE_LIMIT_INFERENCE", "30") or 30)
        webhook_limit = int(os.getenv("DAKOTA_RATE_LIMIT_WEBHOOK", "60") or 60)

        if path in ("/", "/health") or method == "OPTIONS":
            return "exempt", 0, 60
        if (
            path.startswith("/api/intelligence/query")
            or path.startswith("/api/intelligence/research")
            or path.startswith("/api/intelligence/jev/classify")
            or path.startswith("/api/intelligence/jev/analyze")
            or path.startswith("/api/surveillance/qn/train")
            or path.endswith("/jav")
        ):
            return "inference", inference_limit, 60
        if path.startswith("/api/connectors/telegram/") or path.startswith("/api/connectors/whatsapp/"):
            return "webhook", webhook_limit, 60
        return "default", default_limit, 60

    async def __call__(self, scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]], send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        if scope.get("type") != "http" or not is_rate_limit_enabled():
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = (scope.get("method") or "GET").upper()
        bucket, limit, window = self._bucket_and_limit(path, method)
        if bucket == "exempt" or limit <= 0:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        client_ip = client[0] if client else "unknown"
        now = time.monotonic()
        cutoff = now - window
        key = (client_ip, bucket)

        retry_after = 0
        allowed = True
        with self._lock:
            dq = self._buckets.setdefault(key, deque())
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit:
                allowed = False
                retry_after = max(1, int(window - (now - dq[0])) + 1)
            else:
                dq.append(now)

        if not allowed:
            await _send_json_error(
                send,
                429,
                "Rate limit exceeded; please retry shortly.",
                headers=[(b"retry-after", str(retry_after).encode("ascii"))],
            )
            return

        await self.app(scope, receive, send)


class RequestTimeoutMiddleware:
    """Enforce bounded response start timeouts without clipping active SSE streams."""

    def __init__(self, app: ASGIApp, timeout_seconds: float | None = None) -> None:
        self.app = app
        self.explicit_timeout = timeout_seconds

    def _timeout_for_path(self, path: str) -> float:
        base = self.explicit_timeout if self.explicit_timeout is not None else get_request_timeout_seconds()
        # Local Qwen3.5-9B model loads / inference / training can legitimately take >60s on RTX 4060
        if (
            path.startswith("/api/intelligence/query")
            or path.startswith("/api/intelligence/research")
            or path.startswith("/api/intelligence/warmup")
            or path.startswith("/api/intelligence/jev/")
            or path.startswith("/api/surveillance/qn/analyze")
            or path.startswith("/api/surveillance/qn/train")
        ):
            return max(base, 180.0)
        return base

    async def __call__(self, scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]], send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        timeout = self._timeout_for_path(path)
        response_started = asyncio.Event()

        async def wrapped_send(msg: dict[str, Any]) -> None:
            if msg.get("type") == "http.response.start":
                response_started.set()
            await send(msg)

        app_task = asyncio.create_task(self.app(scope, receive, wrapped_send))
        start_wait = asyncio.create_task(response_started.wait())
        try:
            done, _ = await asyncio.wait(
                {app_task, start_wait},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                app_task.cancel()
                try:
                    await app_task
                except (asyncio.CancelledError, Exception):
                    pass
                await _send_json_error(send, 504, "Request timed out while waiting for backend response.")
                return
            if not app_task.done():
                # Response headers already started (e.g., SSE stream); let completion run naturally
                await app_task
            else:
                await app_task
        finally:
            if not start_wait.done():
                start_wait.cancel()
