"""Trace ID propagation middleware.

Adds a `trace_id` to every request (from header or generated) and propagates
it to response headers, structured logs, and audit records.

The logging half uses a ``ContextVar`` plus a ``logging.Filter`` that stamps
records with the current trace id. The previous implementation swapped the
global ``LogRecordFactory`` per request, which raced under concurrent
requests: one request's factory could stamp another's records (and the
restore in ``finally`` could reinstall the wrong factory). The filter is
installed idempotently on the root logger/handlers; records reaching those
handlers therefore carry ``record.trace_id`` (``""`` outside a request)
wherever a formatter references it, exactly as the factory guaranteed
in-request.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

#: Trace id for the request currently being handled on this context.
trace_id_var: ContextVar[str | None] = ContextVar("mcp_gateway_trace_id", default=None)


class TraceIDFilter(logging.Filter):
    """Stamp log records with the current request's trace id."""

    def filter(self, record: logging.LogRecord) -> bool:
        setattr(record, "trace_id", trace_id_var.get() or "")
        return True


_TRACE_ID_FILTER = TraceIDFilter()


def install_trace_id_filter() -> TraceIDFilter:
    """Attach the trace filter to the root logger and its handlers (once).

    Handler filters are what stamp records propagated from child loggers;
    the root-logger filter covers records handled at the root itself.
    Idempotent: the same singleton filter is reused, so repeated calls
    (one per request) are a cheap membership check.
    """
    root = logging.getLogger()
    if _TRACE_ID_FILTER not in root.filters:
        root.addFilter(_TRACE_ID_FILTER)
    for handler in list(root.handlers):
        if _TRACE_ID_FILTER not in handler.filters:
            handler.addFilter(_TRACE_ID_FILTER)
    return _TRACE_ID_FILTER


def get_current_trace_id() -> str:
    """Trace id bound to the current context, or ``""`` outside a request."""
    return trace_id_var.get() or ""


CallableNext = Callable[[Scope, Receive, Send], Awaitable[None]]


class TraceIDMiddleware:
    """Ensure every request has a trace_id for correlation.

    Pure ASGI (not ``BaseHTTPMiddleware``) so the ``ContextVar`` is visible
    to the whole downstream handling of the request and responses are not
    buffered, mirroring ``AuditContextMiddleware``.
    """

    HEADER_NAME = "x-trace-id"
    ALTERNATE_HEADERS = ("mcp-session-id", "x-request-id")

    def __init__(self, app: CallableNext) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers") or []
        }
        trace_id = headers.get(self.HEADER_NAME) or ""
        if not trace_id:
            for alternate in self.ALTERNATE_HEADERS:
                trace_id = headers.get(alternate) or ""
                if trace_id:
                    break
        if not trace_id:
            trace_id = uuid.uuid4().hex

        state = scope.get("state")
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["trace_id"] = trace_id

        install_trace_id_filter()
        token = trace_id_var.set(trace_id)

        async def send_with_trace_id(message: Message) -> None:
            if message.get("type") == "http.response.start":
                response_headers = [
                    (key, value)
                    for key, value in message.get("headers") or []
                    if key.lower() != self.HEADER_NAME.encode("latin-1")
                ]
                response_headers.append(
                    (self.HEADER_NAME.encode("latin-1"), trace_id.encode("latin-1"))
                )
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace_id)
        finally:
            trace_id_var.reset(token)


def get_trace_id(request: Request) -> str:
    """Helper to get trace_id from request state (or the context var)."""
    return getattr(request.state, "trace_id", "") or get_current_trace_id()
