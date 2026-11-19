"""Trace ID propagation middleware.

Adds a `trace_id` to every request (from header or generated) and propagates
it to response headers, structured logs, and audit records.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger(__name__)


class TraceIDMiddleware(BaseHTTPMiddleware):
    """Ensure every request has a trace_id for correlation."""

    HEADER_NAME = "x-trace-id"
    ALTERNATE_HEADERS = ("mcp-session-id", "x-request-id")

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Extract or generate trace ID
        trace_id = request.headers.get(self.HEADER_NAME)
        if not trace_id:
            for h in self.ALTERNATE_HEADERS:
                trace_id = request.headers.get(h)
                if trace_id:
                    break
        if not trace_id:
            trace_id = uuid.uuid4().hex

        # Store on request state for downstream access
        request.state.trace_id = trace_id

        # Add to structured logging context
        old_factory = logging.getLogRecordFactory()

        def record_factory(*args, **kwargs):
            record = old_factory(*args, **kwargs)
            record.trace_id = getattr(request.state, "trace_id", trace_id)
            return record

        logging.setLogRecordFactory(record_factory)
        try:
            response = await call_next(request)
        finally:
            logging.setLogRecordFactory(old_factory)

        # Propagate in response headers
        response.headers[self.HEADER_NAME] = trace_id
        return response


def get_trace_id(request: Request) -> str:
    """Helper to get trace_id from request state."""
    return getattr(request.state, "trace_id", "")