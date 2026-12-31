"""Structured JSON logging for mcp-gateway (shared fleet vocabulary).

Every emitted line is one JSON object with the shared field set:
``timestamp`` (RFC 3339, UTC), ``level``, ``logger``, ``service``,
``version``, ``message``, plus ``trace_id`` and ``request_id`` when
bound to the current request, any caller ``extra=`` fields, OTEL trace
context fields when a valid span context stamped them, and
``exception`` / ``stack`` when present. Caller extras can never
overwrite the core vocabulary keys.

The base formatter, shared vocabulary keys, managed-logger list, handler
installation and uvicorn dictConfig template come from the exact-pinned
``quoin-web`` package. Two host gaps stay here:

* the gateway's established ``trace_id`` field (the package ships only
  ``request_id``) and the OTEL ``otel*`` trace-context fields, emitted only
  while non-empty/valid; :class:`JsonFormatter` is a thin subclass that adds
  them to the shared formatter's payload in the established order;
* the additive installation policy: existing production/launcher root and
  uvicorn handlers are routed through the host JSON formatter and filters
  without being removed, while pytest capture and OTEL SDK logging handlers
  are skipped (they keep their own rendering, and no handler is ever removed).
  :func:`configure_logging` delegates handler reuse/creation and level
  application to ``quoin_web.configure_logging`` and then applies the host
  formatter/filter/additive-jsonify layer; :func:`uvicorn_log_config` starts
  from the shared dictConfig and swaps in the host formatter and
  :class:`~app.middleware.trace_id.TraceIDFilter`.

Correlation reuses the existing carrier from ``app.middleware.trace_id``
(``trace_id_var`` / the shared ``quoin_web`` ``request_id_var``, stamped onto
records by ``TraceIDFilter``): this module installs that same singleton filter
on its handlers and only reads the bound values, never binding its own.

Redaction runs through the shared ``quoin_web`` redaction policy at the source
(handler filter) and again in the formatter, with the one scoped setup-token
exemption in :mod:`app.logging_redaction`.

OTEL interplay: ``telemetry.init_telemetry`` instruments logging with
``set_logging_format=True``, whose record factory stamps
``otelTraceID``/``otelSpanID``/``otelTraceSampled``/``otelServiceName``
onto every record ("0"/``False`` placeholders outside a span, real
values inside one) and whose ``basicConfig`` call is a no-op once this
module's root handler exists. The formatter preserves the OTEL fields
for records carrying a valid (non-zero) trace context and omits the
placeholders otherwise, mirroring the only-when-bound rule for
``trace_id``/``request_id``. Installation is additive only: existing
root handlers (pytest capture, the OTEL SDK logging handler) are
never removed.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection
from typing import Any

from quoin_web import (
    CORE_KEYS as SHARED_CORE_KEYS,
)
from quoin_web import (
    MANAGED_LOGGERS,
)
from quoin_web import (
    JsonFormatter as SharedJsonFormatter,
)
from quoin_web import (
    RedactionFilter as SharedRedactionFilter,
)
from quoin_web import (
    RequestIdFilter as SharedRequestIdFilter,
)
from quoin_web import (
    configure_logging as shared_configure_logging,
)
from quoin_web import (
    uvicorn_log_config as shared_uvicorn_log_config,
)

from app import __version__
from app.logging_redaction import (
    REDACTION_POLICY,
    RESERVED,
    RedactionFilter,
    RedactionPolicy,
    redact_text,
    redact_value,
)
from app.middleware.trace_id import (
    TraceIDFilter,
    install_trace_id_filter,
    request_id_var,
    trace_id_var,
)

__all__ = [
    "CORE_KEYS",
    "MANAGED_LOGGERS",
    "REDACTION_POLICY",
    "RESERVED",
    "SERVICE",
    "JsonFormatter",
    "RedactionFilter",
    "configure_logging",
    "install_json_logging",
    "redact_text",
    "redact_value",
    "uvicorn_log_config",
]

#: Established service identity: ``settings.app_name`` default
#: (config.py), the compose project/hostname, and the OTEL resource
#: ``service.name`` all use this value.
SERVICE = "mcp-gateway"

_OTEL_KEYS = ("otelTraceID", "otelSpanID", "otelTraceSampled", "otelServiceName")

#: Core vocabulary keys an ``extra=`` field may never overwrite. The shared
#: set covers the fleet fields + ``request_id``; the gateway adds its
#: established ``trace_id`` and OTEL trace-context keys (the shared formatter
#: would otherwise treat them as ordinary caller extras).
CORE_KEYS = frozenset(set(SHARED_CORE_KEYS) | {"trace_id", *_OTEL_KEYS})

_BASE_FIELDS = ("timestamp", "level", "logger", "service", "version", "message")
_TRAILING_FIELDS = ("exception", "stack")


def _is_valid_otel_trace_id(value: Any) -> bool:
    """True only for a real (non-placeholder) OTEL trace id."""
    if value is None:
        return False
    text = str(value)
    return text not in ("", "0") and set(text) != {"0"}


class JsonFormatter(SharedJsonFormatter):
    """One JSON object per line, shared fleet field set plus gateway trace fields.

    ``timestamp``/``level``/``logger``/``service``/``version``/``message``
    are always present; ``trace_id``/``request_id`` only while bound
    (the record attr stamped by ``TraceIDFilter``, else the context
    vars); the ``otel*`` trace-context fields only when the logging
    instrumentor stamped a valid trace context; ``exception``/``stack``
    only with exc/stack info; caller extras otherwise pass through
    (redacted, and never overwriting a core key).
    """

    def __init__(
        self,
        *args: Any,
        service: str = SERVICE,
        version: str | None = None,
        policy: RedactionPolicy = REDACTION_POLICY,
        core_keys: Collection[str] = CORE_KEYS,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            *args,
            service=service,
            version=__version__ if version is None else version,
            policy=policy,
            core_keys=core_keys,
            **kwargs,
        )

    def format(self, record: logging.LogRecord) -> str:
        # The shared formatter renders/redacts the base fields, extras,
        # request_id, exception and stack. Re-order its payload to insert the
        # host trace/OTEL fields in the established position while preserving
        # all shared redaction and formatting behavior.
        payload: dict[str, Any] = json.loads(super().format(record))
        ordered: dict[str, Any] = {key: payload[key] for key in _BASE_FIELDS if key in payload}
        special = set(CORE_KEYS) | set(_TRAILING_FIELDS)
        for key, value in payload.items():
            if key not in ordered and key not in special:
                ordered[key] = value
        trace_id = getattr(record, "trace_id", None) or trace_id_var.get()
        if trace_id:
            ordered["trace_id"] = str(trace_id)
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        if request_id:
            ordered["request_id"] = str(request_id)
        otel_trace_id = getattr(record, "otelTraceID", None)
        if _is_valid_otel_trace_id(otel_trace_id):
            ordered["otelTraceID"] = str(otel_trace_id)
            if hasattr(record, "otelSpanID"):
                ordered["otelSpanID"] = str(record.otelSpanID)
            if hasattr(record, "otelTraceSampled"):
                ordered["otelTraceSampled"] = bool(record.otelTraceSampled)
            if hasattr(record, "otelServiceName"):
                ordered["otelServiceName"] = str(record.otelServiceName)
        for key in _TRAILING_FIELDS:
            if key in payload:
                ordered[key] = payload[key]
        return json.dumps(ordered, ensure_ascii=False, default=self._json_default)


_REDACTION_FILTER = RedactionFilter()

# The single root handler this module has installed, if any. Re-creating
# the app (every test does) must never clear root handlers: doing so
# removes pytest's caplog handler and silently swallows log records.
_installed_handler: logging.Handler | None = None


def _is_skippable_handler(handler: logging.Handler) -> bool:
    """Handlers that must keep their own rendering.

    Pytest's capture handler stores records for assertions (it is not a
    production output handler), and the OTEL SDK logging handler emits
    through the logs provider rather than a formatter.
    """
    module = type(handler).__module__
    return module.startswith("_pytest") or module.startswith("opentelemetry")


def _ensure_filters(handler: logging.Handler) -> None:
    """Attach the singleton trace filter and host redaction filter once.

    The shared installer adds bare quoin-web filters with the host policy;
    replace those with the host subclasses (which keep the gateway defaults and
    trace_id stamping) so each handler runs one trace/request-id filter and one
    redaction filter.
    """
    trace_filter = install_trace_id_filter()
    handler.filters = [
        item
        for item in handler.filters
        if not (
            isinstance(item, (SharedRequestIdFilter, SharedRedactionFilter))
            and not isinstance(item, (TraceIDFilter, RedactionFilter))
        )
    ]
    if not any(isinstance(item, TraceIDFilter) for item in handler.filters):
        handler.addFilter(trace_filter)
    if not any(isinstance(item, RedactionFilter) for item in handler.filters):
        handler.addFilter(_REDACTION_FILTER)


def _jsonify_handler(handler: logging.Handler) -> None:
    """Route one existing handler through the JSON formatter and filters."""
    if _is_skippable_handler(handler):
        return
    if not isinstance(handler.formatter, JsonFormatter):
        handler.setFormatter(JsonFormatter())
    _ensure_filters(handler)


def _install_shared_handler(level: int, *, managed_loggers: tuple[str, ...]) -> logging.Handler:
    """Create/reuse the root handler via quoin-web with host formatting."""
    handler = shared_configure_logging(
        level,
        service=SERVICE,
        version=__version__,
        policy=REDACTION_POLICY,
        managed_loggers=managed_loggers,
    )
    handler.setFormatter(JsonFormatter())
    _ensure_filters(handler)
    return handler


def install_json_logging() -> logging.Handler:
    """Install JSON logging on the root handler and managed loggers.

    Creates (once) a stderr handler on the root logger through the shared
    ``quoin-web`` installer — the sink for ``app.*`` and other propagating
    loggers — and routes every existing non-skippable handler of the root and
    managed (uvicorn) loggers through ``JsonFormatter`` with the trace and
    redaction filters, preserving each handler's stream. Idempotent and safe
    to re-run (app creation and per-request from ``TraceIDMiddleware``), so
    handlers configured after import are picked up too. Never removes a
    handler.
    """
    global _installed_handler
    install_trace_id_filter()
    if _installed_handler is None:
        # Keep the current root level (the shared installer also sets levels);
        # managed loggers are left untouched on a bare install.
        _installed_handler = _install_shared_handler(logging.getLogger().level, managed_loggers=())
    root = logging.getLogger()
    if _installed_handler not in root.handlers:
        root.addHandler(_installed_handler)
    for handler in list(root.handlers):
        _jsonify_handler(handler)
    for name in MANAGED_LOGGERS:
        for handler in list(logging.getLogger(name).handlers):
            _jsonify_handler(handler)
    return _installed_handler


def configure_logging(level: str | None = None) -> logging.Handler:
    """Install JSON logging and, when given, apply ``level``.

    There is no console/plain-text opt-out setting: ``log_level`` only
    chooses the verbosity. The level is applied to the root logger and
    the managed uvicorn loggers through the shared quoin-web installer,
    mirroring uvicorn's own log-level handling. Re-calling only re-applies
    the level (and re-jsonifies any handlers configured since), so other
    root handlers survive.
    """
    global _installed_handler
    if level is not None:
        numeric = level if isinstance(level, int) else getattr(logging, level.upper(), logging.INFO)
        _installed_handler = _install_shared_handler(numeric, managed_loggers=MANAGED_LOGGERS)
    return install_json_logging()


def uvicorn_log_config() -> dict[str, Any]:
    """dictConfig mirroring uvicorn's defaults, with JSON handlers.

    Built from the shared ``quoin_web.uvicorn_log_config`` and amended with
    the host formatter (trace/OTEL fields) and ``TraceIDFilter`` so the
    ``python -m app.main`` path (where uvicorn configures logging after this
    package is imported) emits the gateway's full JSON vocabulary from the
    first startup line. The bare ``uvicorn app.main:app`` CLI path
    (the shipped docker/app.Dockerfile CMD) configures uvicorn's plain defaults
    before importing the app; ``install_json_logging`` at import time
    then routes those handlers through the JSON formatter instead.
    """
    config = shared_uvicorn_log_config(
        service=SERVICE,
        version=__version__,
        policy=REDACTION_POLICY,
    )
    for name in ("default", "access"):
        config["formatters"][name]["()"] = "app.logging_config.JsonFormatter"
    config["filters"]["redact"]["()"] = "app.logging_config.RedactionFilter"
    config["filters"]["trace"] = {"()": "app.middleware.trace_id.TraceIDFilter"}
    for name in ("default", "access"):
        config["handlers"][name]["filters"].append("trace")
    # Preserve the established dictConfig logger level spelling.
    for logger_config in config["loggers"].values():
        if "level" in logger_config:
            logger_config["level"] = "INFO"
    return config
