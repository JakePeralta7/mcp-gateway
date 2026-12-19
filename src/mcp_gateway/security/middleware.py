"""Security middleware: request-size validation and rate limiting."""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_gateway.error_handlers import error_response
from mcp_gateway.middleware.trace_id import get_request_id
from mcp_gateway.security.client_ip import client_ip_from_request
from mcp_gateway.security.rate_limit import increment_fixed_window

logger = logging.getLogger(__name__)

_BODY_METHODS = ("POST", "PUT", "PATCH")


async def _send_error(
    scope: Scope,
    receive: Receive,
    send: Send,
    status: int,
    detail: str,
    *,
    code: str,
    extra: dict[str, str] | None = None,
) -> None:
    state = scope.get("state") or {}
    response = error_response(
        status,
        detail,
        code=code,
        request_id=state.get("request_id"),
        instance=scope.get("path"),
        extra=extra,
    )
    await response(scope, receive, send)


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
                await _send_error(
                    scope,
                    receive,
                    send,
                    400,
                    "Invalid Content-Length",
                    code="invalid_content_length",
                    extra={"error": "invalid_content_length"},
                )
                return
            if declared < 0:
                await _send_error(
                    scope,
                    receive,
                    send,
                    400,
                    "Invalid Content-Length",
                    code="invalid_content_length",
                    extra={"error": "invalid_content_length"},
                )
                return
            if declared > self.max_size_bytes:
                await _send_error(
                    scope,
                    receive,
                    send,
                    413,
                    "Request body too large",
                    code="request_too_large",
                    extra={"error": "request_too_large"},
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
                await _send_error(
                    scope,
                    receive,
                    send,
                    413,
                    "Request body too large",
                    code="request_too_large",
                    extra={"error": "request_too_large"},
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
    """Postgres-backed fixed-window rate limiter for authentication endpoints.

    Every replica increments the same ``rate_limit_counters`` rows (one per
    endpoint + client IP + aligned window), so the budget is shared across
    replicas and survives restarts — there is no per-process in-memory state.
    Endpoints are matched exactly (no ``startswith`` over-matching) and the IP
    is the trusted-proxy-resolved client IP (H3). Externally visible behaviour
    is unchanged: 429 with the same error body and a ``Retry-After`` header
    (seconds until the current window ends).

    Fail-open: if the counter store is unavailable the request proceeds (and
    the failure is logged), matching the gateway's degraded-boot posture; the
    auth endpoints themselves still require Postgres to do any work.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        requests_per_window: int = 5,
        window_seconds: int = 60,
        endpoints: list[str] | None = None,
        db_factory: async_sessionmaker[AsyncSession] | None = None,
        trusted_proxies: str = "",
    ) -> None:
        super().__init__(app)
        self.requests_per_window = requests_per_window
        self.window_seconds = window_seconds
        self.endpoints = frozenset(endpoints or ["/api/auth/login", "/api/admin/bootstrap"])
        self.db_factory = db_factory
        # Injected by the middleware registry; empty trusts no proxy header.
        self.trusted_proxies = trusted_proxies

    async def dispatch(self, request: Request, call_next: Callable) -> JSONResponse:
        if request.url.path not in self.endpoints:
            return await call_next(request)

        if self.db_factory is None:
            return await call_next(request)

        client_ip = client_ip_from_request(request, self.trusted_proxies) or "unknown"
        endpoint = request.url.path
        try:
            decision = await increment_fixed_window(
                self.db_factory,
                scope=endpoint,
                key=client_ip,
                limit=self.requests_per_window,
                window_seconds=self.window_seconds,
            )
        except Exception:  # noqa: BLE001 - fail open; endpoints still need the DB
            logger.warning(
                "rate-limit counter unavailable; allowing request",
                extra={"endpoint": endpoint, "client_ip": client_ip},
                exc_info=True,
            )
            return await call_next(request)

        if not decision.allowed:
            detail = (
                f"Too many requests. Maximum {self.requests_per_window} "
                f"requests per {self.window_seconds} seconds."
            )
            return error_response(
                429,
                detail,
                code="rate_limit_exceeded",
                request_id=get_request_id(request) or None,
                instance=request.url.path,
                headers={"Retry-After": str(decision.retry_after_seconds)},
                extra={"error": "rate_limit_exceeded"},
            )

        return await call_next(request)
