"""Security middleware: request-size validation and rate limiting."""

from __future__ import annotations

import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_gateway.security.client_ip import client_ip_from_request

_BODY_METHODS = ("POST", "PUT", "PATCH")


async def _send_json(send: Send, status: int, payload: dict[str, str]) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestSizeLimitMiddleware:
    """Limit the request body size (DOS protection).

    Implemented as a pure ASGI middleware rather than ``BaseHTTPMiddleware``
    so the body is actually streamed and byte-counted: previously only the
    ``Content-Length`` header was inspected, so a chunked / header-less body
    bypassed the limit entirely, and a malformed header made ``int()`` raise
    (surfacing as a 500).  Now a malformed ``Content-Length`` is a 400 and an
    unknown-length body is buffered only up to ``max_size_bytes + 1`` bytes and
    rejected with a 413 the moment it exceeds the cap.
    """

    def __init__(self, app: ASGIApp, max_size_bytes: int) -> None:
        self.app = app
        self.max_size_bytes = max_size_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers") or []
        }
        content_length = headers.get("content-length")
        chunked = "chunked" in headers.get("transfer-encoding", "").lower()

        if content_length is not None and not chunked:
            try:
                declared = int(content_length)
            except ValueError:
                await _send_json(
                    send,
                    400,
                    {"error": "invalid_content_length", "detail": "Invalid Content-Length"},
                )
                return
            if declared < 0:
                await _send_json(
                    send,
                    400,
                    {"error": "invalid_content_length", "detail": "Invalid Content-Length"},
                )
                return
            if declared > self.max_size_bytes:
                await _send_json(
                    send,
                    413,
                    {"error": "request_too_large", "detail": "Request body too large"},
                )
                return
            await self.app(scope, receive, send)
            return

        # Unknown length (chunked transfer or no header): buffer with a hard cap.
        body = bytearray()
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            if len(body) > self.max_size_bytes:
                await _send_json(
                    send,
                    413,
                    {"error": "request_too_large", "detail": "Request body too large"},
                )
                return
            more_body = message.get("more_body", False)

        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """In-memory, per-IP rate limiter for authentication endpoints.

    Bounded: at most ``max_tracked_ips`` source IPs are remembered (LRU
    eviction when full) and expired entries are pruned on access plus a coarse
    periodic sweep, so many distinct source IPs can no longer grow the table
    without limit (H5).  Endpoints are matched exactly (no ``startswith``
    over-matching) and the IP is the trusted-proxy-resolved client IP (H3).

    Suitable for a single instance; use a shared store (Redis) in production.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        requests_per_window: int = 5,
        window_seconds: int = 60,
        endpoints: list[str] | None = None,
        max_tracked_ips: int = 10_000,
    ) -> None:
        super().__init__(app)
        self.requests_per_window = requests_per_window
        self.window_seconds = window_seconds
        self.endpoints = frozenset(endpoints or ["/api/auth/login", "/api/admin/bootstrap"])
        self.max_tracked_ips = max_tracked_ips
        # {ip: [(timestamp, endpoint), ...]} ordered LRU (least recently used first)
        self.request_log: OrderedDict[str, list[tuple[float, str]]] = OrderedDict()
        self._last_sweep = time.time()

    def _sweep(self, now: float) -> None:
        self._last_sweep = now
        dead = [
            ip
            for ip, entries in self.request_log.items()
            if not any(now - ts < self.window_seconds for ts, _ in entries)
        ]
        for ip in dead:
            del self.request_log[ip]

    async def dispatch(
        self, request: Request, call_next: Callable
    ) -> JSONResponse:
        if request.url.path not in self.endpoints:
            return await call_next(request)

        client_ip = client_ip_from_request(request) or "unknown"
        endpoint = request.url.path
        now = time.time()

        if now - self._last_sweep >= self.window_seconds:
            self._sweep(now)

        entries = [
            (ts, ep)
            for ts, ep in self.request_log.pop(client_ip, [])
            if now - ts < self.window_seconds
        ]

        endpoint_requests = sum(1 for _, ep in entries if ep == endpoint)
        if endpoint_requests >= self.requests_per_window:
            retry_after = self.window_seconds
            if entries:
                oldest = min(ts for ts, _ in entries)
                retry_after = max(1, math.ceil(self.window_seconds - (now - oldest)))
                self.request_log[client_ip] = entries
            detail = (
                f"Too many requests. Maximum {self.requests_per_window} "
                f"requests per {self.window_seconds} seconds."
            )
            return JSONResponse(
                {"error": "rate_limit_exceeded", "detail": detail},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )

        entries.append((now, endpoint))
        self.request_log[client_ip] = entries
        if len(self.request_log) > self.max_tracked_ips:
            self.request_log.popitem(last=False)

        return await call_next(request)
