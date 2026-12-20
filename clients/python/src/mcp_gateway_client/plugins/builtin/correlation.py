"""Request correlation: ``X-Request-ID`` and pass-through ``traceparent``.

The request id is stable for the whole logical call (including retries): the
caller's value wins, otherwise one UUID hex is generated. A valid W3C
``traceparent`` is passed through byte-for-byte; an invalid or absent one is
never replaced with an invented value.
"""

from __future__ import annotations

import re
import uuid

from ..base import Plugin, PluginSlot, RequestContext

__all__ = ["CorrelationPlugin", "is_valid_traceparent"]

_TRACEPARENT_RE = re.compile(r"^(?P<version>[0-9a-f]{2})-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")


def is_valid_traceparent(value: str) -> bool:
    """Whether ``value`` is a W3C traceparent worth propagating."""
    if not isinstance(value, str):
        return False
    match = _TRACEPARENT_RE.match(value)
    if match is None:
        return False
    if match.group("version") == "ff":
        return False
    _, trace_id, span_id, _ = value.split("-")
    return trace_id != "0" * 32 and span_id != "0" * 16


class CorrelationPlugin(Plugin):
    """Set ``X-Request-ID`` and propagate (never invent) ``traceparent``."""

    id = "correlation"
    slot = PluginSlot.CORRELATION

    def __init__(self, *, traceparent: str | None = None) -> None:
        self._traceparent = traceparent

    def before_request(self, ctx: RequestContext) -> None:
        request_id = ctx.request_id or uuid.uuid4().hex
        ctx.headers.set("X-Request-ID", request_id)

        candidate = ctx.headers.get("traceparent") or self._traceparent
        if candidate is not None and is_valid_traceparent(candidate):
            ctx.headers.set("traceparent", candidate)
