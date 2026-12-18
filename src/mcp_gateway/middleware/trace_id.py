"""Trace ID propagation middleware.

Adds a `trace_id` to every request (from header or generated) and propagates
it to response headers, structured logs, and audit records. Also honors an
inbound `X-Request-ID` (or generates a UUID) and echoes it as
`x-request-id` on every HTTP response, including errors, for correlation
with admin-API clients.

The logging half uses context variables plus a ``logging.Filter`` that stamps
records with the current trace id and request id. The previous implementation
swapped the global ``LogRecordFactory`` per request, which raced under
concurrent requests: one request's factory could stamp another's records (and
the restore in ``finally`` could reinstall the wrong factory). The filter is
installed idempotently on the root logger/handlers; records reaching those
handlers therefore carry ``record.trace_id`` (``""`` outside a request)
wherever a formatter references it, exactly as the factory guaranteed
in-request. ``record.request_id`` is attached only while a request id is
bound, so JSON log formatters omit the field entirely outside a request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

#: Trace id for the request currently being handled on this context.
trace_id_var: ContextVar[str | None] = ContextVar("mcp_gateway_trace_id", default=None)

#: Request id for the request currently being handled on this context.
request_id_var: ContextVar[str | None] = ContextVar("mcp_gateway_request_id", default=None)

#: Media type of the canonical error envelope (RFC 9457).
_PROBLEM_JSON = b"application/problem+json"


def _unhandled_exception_body(request_id: str, path: str) -> bytes:
    """Body for a downstream exception escaping before any response started.

    Built from the shared envelope builder so the synthesized 500 matches the
    registered exception handler's shape (canonical fields plus the legacy
    ``detail`` alias) and carries the request id.
    """
    from mcp_gateway.error_handlers import UNHANDLED_EXCEPTION_DETAIL, build_error_envelope

    payload = build_error_envelope(
        500,
        UNHANDLED_EXCEPTION_DETAIL,
        code="internal_error",
        request_id=request_id,
        instance=path or None,
    )
    return json.dumps(payload).encode("utf-8")


class TraceIDFilter(logging.Filter):
    """Stamp log records with the current request's trace and request ids."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = trace_id_var.get() or ""
        request_id = request_id_var.get()
        if request_id is not None:
            record.request_id = request_id
        else:
            # Omit the field entirely outside a request (rather than emitting
            # an empty/null value or a caller-supplied ``extra=``): only the
            # bound value may stamp the record, so the id can neither be
            # spoofed nor leak in unbound.
            record.__dict__.pop("request_id", None)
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


def get_current_request_id() -> str:
    """Request id bound to the current context, or ``""`` outside a request."""
    return request_id_var.get() or ""


CallableNext = Callable[[Scope, Receive, Send], Awaitable[None]]


class TraceIDMiddleware:
    """Ensure every request has a trace_id for correlation.

    Pure ASGI (not ``BaseHTTPMiddleware``) so the context variables are
    visible to the whole downstream handling of the request and responses
    are not buffered, mirroring ``AuditContextMiddleware``.

    The trace id keeps its established resolution (``x-trace-id``, then the
    ``mcp-session-id``/``x-request-id`` alternates, then a generated hex UUID)
    so MCP transport semantics are unchanged. The request id is resolved
    independently: the inbound ``X-Request-ID`` when present and non-blank,
    otherwise a generated UUID. Both ids are echoed on the response and
    bound for log correlation during the request.

    An unhandled exception downstream has no response yet: a canonical
    ``application/problem+json`` 500 envelope is sent here (Starlette's
    ``ServerErrorMiddleware``, outside this middleware, sees the response
    has started and does not send a second one) and the exception still
    propagates for server/test logging. Cancellation is never synthesized
    into a response.
    """

    HEADER_NAME = "x-trace-id"
    REQUEST_HEADER_NAME = "x-request-id"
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
        inbound_request_id = (headers.get(self.REQUEST_HEADER_NAME) or "").strip()
        request_id = inbound_request_id or str(uuid.uuid4())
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
        state["request_id"] = request_id

        install_trace_id_filter()
        # Re-run JSON install so handlers configured after import (e.g. a
        # launcher's dictConfig) are routed through the JSON formatter;
        # idempotent once everything is installed. Imported lazily to
        # avoid a cycle (logging_config imports the context vars above).
        from mcp_gateway.logging_config import install_json_logging

        install_json_logging()
        token = trace_id_var.set(trace_id)
        request_token = request_id_var.set(request_id)
        response_started = False

        async def send_with_trace_id(message: Message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
                stamped = {
                    self.HEADER_NAME.encode("latin-1"),
                    self.REQUEST_HEADER_NAME.encode("latin-1"),
                }
                response_headers = [
                    (key, value)
                    for key, value in message.get("headers") or []
                    if key.lower() not in stamped
                ]
                response_headers.append(
                    (self.HEADER_NAME.encode("latin-1"), trace_id.encode("latin-1"))
                )
                response_headers.append(
                    (self.REQUEST_HEADER_NAME.encode("latin-1"), request_id.encode("latin-1"))
                )
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            if not response_started:
                logger.exception(
                    "unhandled exception during request handling method=%s path=%s",
                    scope.get("method", ""),
                    scope.get("path", ""),
                )
                body = _unhandled_exception_body(request_id, str(scope.get("path") or ""))
                await send_with_trace_id(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [
                            (b"content-type", _PROBLEM_JSON),
                            (b"content-length", str(len(body)).encode("ascii")),
                        ],
                    }
                )
                await send_with_trace_id({"type": "http.response.body", "body": body})
            raise
        finally:
            request_id_var.reset(request_token)
            trace_id_var.reset(token)


def get_trace_id(request: Request) -> str:
    """Helper to get trace_id from request state (or the context var)."""
    return getattr(request.state, "trace_id", "") or get_current_trace_id()


def get_request_id(request: Request) -> str:
    """Helper to get request_id from request state (or the context var)."""
    return getattr(request.state, "request_id", "") or get_current_request_id()
