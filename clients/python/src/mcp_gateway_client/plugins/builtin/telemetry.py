"""One metric per logical call, emitted to a caller-supplied callback.

Telemetry is best-effort: a callback that raises is recorded as a
:class:`~mcp_gateway_client.plugins.base.PluginIssue` and never changes the
outcome of the call. The callback may be wrapped with a redactor so
server-controlled strings (request id, error code) never leak secrets.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from ..base import ErrorContext, Plugin, PluginSlot, ResponseContext

__all__ = ["RequestMetric", "TelemetryPlugin"]


@dataclass(frozen=True, slots=True)
class RequestMetric:
    """One measured logical request."""

    operation_id: str
    method: str
    status: int | None
    duration_ms: float
    attempts: int
    error_code: str | None
    request_id: str | None


class TelemetryPlugin(Plugin):
    """Emit a :class:`RequestMetric` on success and on failure."""

    id = "telemetry"
    slot = PluginSlot.OBSERVABILITY
    best_effort = True

    def __init__(
        self,
        callback: Callable[[RequestMetric], None],
        *,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        self._callback = callback
        self._redact = redact or (lambda text: text)

    def after_response(self, ctx: ResponseContext) -> None:
        # The executor defers success until every after_response hook passed,
        # so a failing response hook yields one error metric instead of a
        # premature success metric followed by an error metric.
        if ctx._success_deferred:
            return
        self._emit_success(ctx)

    def after_success(self, ctx: ResponseContext) -> None:
        self._emit_success(ctx)

    def _emit_success(self, ctx: ResponseContext) -> None:
        self._emit(
            RequestMetric(
                operation_id=ctx.operation.id,
                method=ctx.operation.method,
                status=ctx.status,
                duration_ms=ctx.duration_ms,
                attempts=ctx.attempts,
                error_code=None,
                request_id=ctx.request_id,
            )
        )

    def on_error(self, ctx: ErrorContext) -> None:
        error = ctx.error
        self._emit(
            RequestMetric(
                operation_id=ctx.operation.id,
                method=ctx.operation.method,
                status=getattr(error, "status", None),
                duration_ms=ctx.duration_ms,
                attempts=ctx.attempts,
                error_code=getattr(error, "code", type(error).__name__),
                request_id=ctx.request_id,
            )
        )

    def _emit(self, metric: RequestMetric) -> None:
        self._callback(
            replace(
                metric,
                request_id=None if metric.request_id is None else self._redact(metric.request_id),
                error_code=None if metric.error_code is None else self._redact(metric.error_code),
            )
        )
