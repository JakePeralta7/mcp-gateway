"""Structured JSON logging for mcp-gateway (shared fleet vocabulary).

Every emitted line is one JSON object with the shared field set:
``timestamp`` (RFC 3339, UTC), ``level``, ``logger``, ``service``,
``version``, ``message``, plus ``trace_id`` and ``request_id`` when
bound to the current request, any caller ``extra=`` fields, OTEL trace
context fields when a valid span context stamped them, and
``exception`` / ``stack`` when present. Caller extras can never
overwrite the core vocabulary keys.

Correlation reuses the existing carrier from
``mcp_gateway.middleware.trace_id`` (``trace_id_var`` /
``request_id_var``, stamped onto records by ``TraceIDFilter``): this
module installs that same singleton filter on its handlers and only
reads the bound values, never binding its own.

Redaction runs at the source (handler filter plus formatter, adapted
from the dispatch-mcp ``runtime.safe_message`` patterns via Dispatch
T65a) so credential-shaped values in messages, extras, and exception
text never reach an emitted line. The one scoped exemption is the
first-run setup-token emission itself (``setup_token=%s`` on logger
``mcp_gateway.auth.bootstrap``, ``auth/bootstrap.py``): the operator
retrieves the token by grepping the logs, and it rotates per boot and
dies once setup completes. The exemption matches that exact
logger+template pair only (see ``_is_bootstrap_emission``); every
other ``*_token=`` shape is redacted. Tests pin both directions.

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
from datetime import UTC, datetime
from typing import Any

from mcp_gateway import __version__
from mcp_gateway.logging_redaction import (
    RESERVED,
    RedactionFilter,
    _is_bootstrap_emission,
    redact_text,
    redact_value,
)
from mcp_gateway.middleware.trace_id import (
    install_trace_id_filter,
    request_id_var,
    trace_id_var,
)

#: Established service identity: ``settings.app_name`` default
#: (config.py), the compose project/hostname, and the OTEL resource
#: ``service.name`` all use this value.
SERVICE = "mcp-gateway"

# Core vocabulary keys an ``extra=`` field may never overwrite. The
# trace/request ids are additionally re-stamped unconditionally by
# TraceIDFilter, and the OTEL keys are stamped by the logging
# instrumentor's record factory, so a spoofed extra cannot win either way.
CORE_KEYS = {
    "timestamp",
    "level",
    "logger",
    "service",
    "version",
    "message",
    "trace_id",
    "request_id",
    "exception",
    "stack",
    "otelTraceID",
    "otelSpanID",
    "otelTraceSampled",
    "otelServiceName",
}


def _rfc3339_utc(epoch_seconds: float) -> str:
    """RFC 3339 UTC timestamp for a record's creation time."""
    return (
        datetime.fromtimestamp(epoch_seconds, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _is_valid_otel_trace_id(value: Any) -> bool:
    """True only for a real (non-placeholder) OTEL trace id."""
    if value is None:
        return False
    text = str(value)
    return text not in ("", "0") and set(text) != {"0"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line, shared fleet field set.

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
        **kwargs: Any,
    ) -> None:
        # Uvicorn's Config.configure_logging injects ``use_colors`` into
        # formatter dicts named default/access when a colour setting is
        # explicit; JSON lines never carry colour, so accept and drop it.
        kwargs.pop("use_colors", None)
        super().__init__(*args, **kwargs)
        self._service = service
        self._version = __version__ if version is None else version

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _rfc3339_utc(record.created),
            "level": record.levelname,
            "logger": record.name,
            "service": self._service,
            "version": self._version,
            "message": (
                record.getMessage()
                if _is_bootstrap_emission(record)
                else redact_text(record.getMessage())
            ),
        }
        for key, value in record.__dict__.items():
            if key in CORE_KEYS or key in RESERVED or key.startswith("_"):
                continue
            payload[key] = redact_value(value, key)
        trace_id = getattr(record, "trace_id", None) or trace_id_var.get()
        if trace_id:
            payload["trace_id"] = str(trace_id)
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        if request_id:
            payload["request_id"] = str(request_id)
        otel_trace_id = getattr(record, "otelTraceID", None)
        if _is_valid_otel_trace_id(otel_trace_id):
            payload["otelTraceID"] = str(otel_trace_id)
            if hasattr(record, "otelSpanID"):
                payload["otelSpanID"] = str(record.otelSpanID)
            if hasattr(record, "otelTraceSampled"):
                payload["otelTraceSampled"] = bool(record.otelTraceSampled)
            if hasattr(record, "otelServiceName"):
                payload["otelServiceName"] = str(record.otelServiceName)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack"] = redact_text(self.formatStack(record.stack_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


_REDACTION_FILTER = RedactionFilter()

# Loggers uvicorn configures itself (its dictConfig runs before the app
# module is imported under the bare ``uvicorn`` CLI, and replaces the
# handlers again unless ``uvicorn_log_config`` is passed): their handlers
# must not stay plain-text. They are non-propagating, so the root handler
# alone would never see their records.
_MANAGED_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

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


def _jsonify_handler(handler: logging.Handler) -> None:
    """Route one existing handler through the JSON formatter and filters."""
    if _is_skippable_handler(handler):
        return
    if not isinstance(handler.formatter, JsonFormatter):
        handler.setFormatter(JsonFormatter())
    trace_filter = install_trace_id_filter()
    for flt in (trace_filter, _REDACTION_FILTER):
        if flt not in handler.filters:
            handler.addFilter(flt)


def install_json_logging() -> logging.Handler:
    """Install JSON logging on the root handler and managed loggers.

    Creates (once) a stderr handler on the root logger — the sink for
    ``mcp_gateway.*`` and other propagating loggers — and routes every
    existing non-skippable handler of the root and managed (uvicorn)
    loggers through ``JsonFormatter`` with the trace and redaction
    filters, preserving each handler's stream. Idempotent and safe to
    re-run (app creation and per-request from ``TraceIDMiddleware``),
    so handlers configured after import are picked up too. Never
    removes a handler.
    """
    global _installed_handler
    trace_filter = install_trace_id_filter()
    if _installed_handler is None:
        handler: logging.Handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        handler.addFilter(trace_filter)
        handler.addFilter(_REDACTION_FILTER)
        _installed_handler = handler
    root = logging.getLogger()
    if _installed_handler not in root.handlers:
        root.addHandler(_installed_handler)
    for handler in list(root.handlers):
        _jsonify_handler(handler)
    for name in _MANAGED_LOGGERS:
        for handler in list(logging.getLogger(name).handlers):
            _jsonify_handler(handler)
    return _installed_handler


def configure_logging(level: str | None = None) -> logging.Handler:
    """Install JSON logging and, when given, apply ``level``.

    There is no console/plain-text opt-out setting: ``log_level`` only
    chooses the verbosity. The level is applied to the root logger and
    the managed uvicorn loggers, mirroring uvicorn's own log-level
    handling. Re-calling only re-applies the level (and re-jsonifies
    any handlers configured since), so other root handlers survive.
    """
    handler = install_json_logging()
    if level is not None:
        numeric = getattr(logging, level.upper(), logging.INFO)
        logging.getLogger().setLevel(numeric)
        for name in _MANAGED_LOGGERS:
            logging.getLogger(name).setLevel(numeric)
    return handler


def uvicorn_log_config() -> dict[str, Any]:
    """dictConfig mirroring uvicorn's defaults, with JSON handlers.

    Passed to ``uvicorn.run`` by ``mcp_gateway.main:main`` so the
    ``python -m mcp_gateway.main`` path (where uvicorn configures
    logging after this package is imported) emits JSON from the first
    startup line. The bare ``uvicorn mcp_gateway.main:app`` CLI path
    (the shipped Dockerfile CMD) configures uvicorn's plain defaults
    before importing the app; ``install_json_logging`` at import time
    then routes those handlers through the JSON formatter instead.
    """
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {"()": "mcp_gateway.logging_config.JsonFormatter"},
            "access": {"()": "mcp_gateway.logging_config.JsonFormatter"},
        },
        "filters": {
            "trace": {"()": "mcp_gateway.middleware.trace_id.TraceIDFilter"},
            "redact": {"()": "mcp_gateway.logging_config.RedactionFilter"},
        },
        "handlers": {
            "default": {
                "formatter": "default",
                "class": "logging.StreamHandler",
                "stream": "ext://sys.stderr",
                "filters": ["trace", "redact"],
            },
            "access": {
                "formatter": "access",
                "class": "logging.StreamHandler",
                "stream": "ext://sys.stdout",
                "filters": ["trace", "redact"],
            },
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False},
        },
    }
