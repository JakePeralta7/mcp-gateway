"""Trace ID propagation middleware.

Adds a `trace_id` to every request (from header or generated) and propagates
it to response headers, structured logs, and audit records. Also honors an
inbound `X-Request-ID` (or generates a UUID) and echoes it as
`x-request-id` on every HTTP response, including errors, for correlation
with admin-API clients.

Request-id normalization/binding/filtering/header stamping and the escaping-
exception response bridge come from the exact-pinned ``quoin-web``
``RequestIdFilter``/``RequestIdMiddleware``/``build_problem_response``. The
gateway adds only the pieces the package does not ship: the established
``trace_id`` context var + alternate-header resolution (``x-trace-id``, then
``mcp-session-id``/``x-request-id``, then a generated hex UUID), the
``TraceIDFilter`` stamping ``record.trace_id`` alongside the shared request-id
filter, and a custom error responder that preserves the gateway's canonical
500 envelope (fixed safe detail, request id, request path instance) and safely
logs the failure (method, matched route template, exception class only — no
raw path, traceback or exception text).

The previous implementation swapped the global ``LogRecordFactory`` per
request, which raced under concurrent requests: one request's factory could
stamp another's records (and the restore in ``finally`` could reinstall the
wrong factory). The filter is installed idempotently on the root
logger/handlers; records reaching those handlers therefore carry
``record.trace_id`` (``""`` outside a request) wherever a formatter references
it, exactly as the factory guaranteed in-request. ``record.request_id`` is
attached only while a request id is bound, so JSON log formatters omit the
field entirely outside a request.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from quoin_web import (
    ProblemResponse,
    RequestIdFilter,
    RequestIdMiddleware,
    build_problem_response,
    request_id_var,
)
from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

#: Trace id for the request currently being handled on this context.
trace_id_var: ContextVar[str | None] = ContextVar("mcp_gateway_trace_id", default=None)

# ``request_id_var`` is re-exported from quoin_web so the shared request-id
# filter/middleware and the host JSON formatter share one carrier.


async def _unhandled_error_response(
    scope: Scope, request_id: str, exc: BaseException
) -> ProblemResponse:
    """Build the canonical 500 problem response for an escaping exception.

    The outer request middleware catches an exception before any response has
    started, logs a secret-free line (method, matched route template and
    exception class only) and returns a ``quoin_web`` raw-ASGI
    :class:`ProblemResponse` with the gateway's fixed safe detail, request id
    and request path instance. The exception still propagates unchanged.
    """
    from app.error_handlers import UNHANDLED_EXCEPTION_DETAIL

    path = str(scope.get("path") or "")
    method = str(scope.get("method") or "")
    route = scope.get("route")
    template = getattr(route, "path", None)
    safe_route = template if isinstance(template, str) and template else "<unmatched>"
    logger.error(
        "unhandled exception during request handling method=%s path=%s (%s)",
        method,
        safe_route,
        type(exc).__name__,
    )
    return build_problem_response(
        status=500,
        detail=UNHANDLED_EXCEPTION_DETAIL,
        code="internal_error",
        title="Internal Server Error",
        instance=path or None,
        request_id=request_id,
    )


class TraceIDFilter(RequestIdFilter):
    """Stamp log records with the current request's trace and request ids.

    Request-id stamping (never spoofable, removed outside a request) delegates
    to the shared ``quoin_web`` filter; the host adds the established
    ``trace_id`` attribute (``""`` outside a request).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = trace_id_var.get() or ""
        super().filter(record)
        # Preserve the historical exact semantics for an explicitly-bound
        # empty request id: record the value rather than dropping it. The
        # formatter still omits an empty rendered id.
        request_id = request_id_var.get()
        if request_id is not None and not request_id:
            record.request_id = request_id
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


class TraceIDMiddleware(RequestIdMiddleware):
    """Ensure every request has a trace_id for correlation.

    Pure ASGI (not ``BaseHTTPMiddleware``) so the context variables are
    visible to the whole downstream handling of the request and responses
    are not buffered, mirroring ``AuditContextMiddleware``. Request-id
    resolution, validation, response-header stamping and the escaping-
    exception 500 bridge delegate to the shared ``quoin-web``
    ``RequestIdMiddleware``; this host wrapper adds the trace id.

    The trace id keeps its established resolution (``x-trace-id``, then the
    ``mcp-session-id``/``x-request-id`` alternates, then a generated hex UUID)
    so MCP transport semantics are unchanged. The request id is resolved
    independently by the shared middleware (inbound ``X-Request-ID`` when it
    fits the bounded header-safe contract, otherwise a generated UUID). Both
    ids are echoed on the response and bound for log correlation during the
    request.

    An unhandled exception downstream has no response yet: the shared request-
    id middleware invokes the host responder, which logs safely and sends a
    canonical ``application/problem+json`` 500 envelope here (Starlette's
    ``ServerErrorMiddleware``, outside this middleware, sees the response has
    started and does not send a second one) and the exception still propagates
    for server/test logging. Cancellation is never synthesized into a
    response.
    """

    HEADER_NAME = "x-trace-id"
    REQUEST_HEADER_NAME = "x-request-id"
    ALTERNATE_HEADERS = ("mcp-session-id", "x-request-id")

    def __init__(self, app: CallableNext) -> None:
        super().__init__(app, error_responder=_unhandled_error_response)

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
        # Re-run JSON install so handlers configured after import (e.g. a
        # launcher's dictConfig) are routed through the JSON formatter;
        # idempotent once everything is installed. Imported lazily to
        # avoid a cycle (logging_config imports the context vars above).
        from app.logging_config import install_json_logging

        install_json_logging()
        token = trace_id_var.set(trace_id)

        async def send_with_trace_id(message: Message) -> None:
            if message.get("type") == "http.response.start":
                stamped = self.HEADER_NAME.encode("latin-1")
                response_headers = [
                    (key, value)
                    for key, value in message.get("headers") or []
                    if key.lower() != stamped
                ]
                response_headers.append((stamped, trace_id.encode("latin-1")))
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            # The shared middleware resolves/binds request_id, stamps
            # x-request-id (replacing duplicates), invokes the host error
            # responder before any response starts, and resets its context var.
            await super().__call__(scope, receive, send_with_trace_id)
        finally:
            trace_id_var.reset(token)


def get_request_id(request: Request) -> str:
    """Helper to get request_id from request state (or the context var)."""
    return getattr(request.state, "request_id", "") or get_current_request_id()
