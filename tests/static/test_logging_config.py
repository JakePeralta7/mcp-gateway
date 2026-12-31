"""Tests for the shared structured JSON log vocabulary (T65b).

Mirrors the Dispatch T65a suite, adapted for the gateway: correlation
is the existing ``trace_id``/``request_id`` pair bound by
``TraceIDMiddleware``/``TraceIDFilter`` (no module-local carrier), the
scoped redaction exemption is the first-admin setup-token emission,
and OTEL logging-instrumentation fields are preserved only for a
valid trace context. The capture handler attaches the production
filters so bound ids are stamped exactly as in service.
"""

from __future__ import annotations

import io
import json
import logging
import logging.config
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
import quoin_web

from app import __version__, logging_config
from app.logging_config import (
    CORE_KEYS,
    SERVICE,
    JsonFormatter,
    RedactionFilter,
    configure_logging,
    install_json_logging,
    redact_text,
    uvicorn_log_config,
)
from app.logging_redaction import REDACTION_POLICY
from app.middleware.trace_id import (
    TraceIDFilter,
    TraceIDMiddleware,
    request_id_var,
    trace_id_var,
)

SHARED_FIELDS = {"timestamp", "level", "logger", "service", "version", "message"}
CORRELATION_FIELDS = {"trace_id", "request_id"}
RFC3339_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

_BOOTSTRAP_TEMPLATE = (
    "First-admin setup token minted (single-use); enter it in the setup wizard: setup_token=%s"
)


def _record(
    *,
    name: str = "app.test",
    level: int = logging.INFO,
    msg: str = "hello",
    args: tuple[object, ...] = (),
    created: float = 1700000000.123,
    exc_info: Any = None,
    stack_info: str | None = None,
) -> logging.LogRecord:
    record = logging.LogRecord(
        name=name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=exc_info,
        sinfo=stack_info,
    )
    record.created = created
    return record


@contextmanager
def _captured(logger_name: str) -> Iterator[io.StringIO]:
    """Capture one logger's emitted JSON lines through the real filters."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(TraceIDFilter())
    handler.addFilter(RedactionFilter())
    logger = logging.getLogger(logger_name)
    old_level, old_propagate = logger.level, logger.propagate
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        yield stream
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate


def _payloads(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_json_formatter_emits_shared_field_set() -> None:
    payload = json.loads(JsonFormatter().format(_record(msg="hello %s", args=("world",))))

    assert set(payload) == SHARED_FIELDS
    assert list(payload) == [
        "timestamp",
        "level",
        "logger",
        "service",
        "version",
        "message",
    ]
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert payload["service"] == "mcp-gateway"
    assert payload["service"] == SERVICE
    assert payload["version"] == __version__
    assert payload["message"] == "hello world"


def test_timestamp_is_rfc3339_utc_on_known_epochs() -> None:
    formatter = JsonFormatter()

    created = datetime(2026, 12, 15, 1, 2, 3, 456000, tzinfo=UTC).timestamp()
    timestamp = json.loads(formatter.format(_record(created=created)))["timestamp"]
    assert timestamp == "2026-12-15T01:02:03.456Z"
    assert RFC3339_UTC.fullmatch(timestamp)
    parsed = datetime.fromisoformat(timestamp)
    assert parsed.tzinfo == UTC
    assert parsed == datetime(2026, 12, 15, 1, 2, 3, 456000, tzinfo=UTC)

    epoch = json.loads(formatter.format(_record(created=0.0)))["timestamp"]
    assert epoch == "1970-01-01T00:00:00.000Z"
    assert RFC3339_UTC.fullmatch(epoch)


def test_correlation_ids_present_only_when_bound() -> None:
    trace_token = trace_id_var.set("trace-456")
    request_token = request_id_var.set("corr-456")
    try:
        with _captured("app.test") as stream:
            logging.getLogger("app.test").info("inside")
        (inside,) = _payloads(stream)
    finally:
        request_id_var.reset(request_token)
        trace_id_var.reset(trace_token)

    assert inside["trace_id"] == "trace-456"
    assert inside["request_id"] == "corr-456"
    assert set(inside) == SHARED_FIELDS | CORRELATION_FIELDS

    with _captured("app.test") as stream:
        logging.getLogger("app.test").info("outside")
    (outside,) = _payloads(stream)
    assert "trace_id" not in outside
    assert "request_id" not in outside
    assert set(outside) == SHARED_FIELDS


def test_extras_exception_and_stack_are_preserved() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        record = _record(
            level=logging.ERROR,
            exc_info=sys.exc_info(),
            stack_info="Stack (most recent call last):\n  <stack frame>",
        )
    record.event_id = "evt-1"
    payload = json.loads(JsonFormatter().format(record))

    assert payload["level"] == "ERROR"
    assert payload["event_id"] == "evt-1"
    assert "Traceback (most recent call last)" in payload["exception"]
    assert "ValueError: boom" in payload["exception"]
    assert payload["stack"] == "Stack (most recent call last):\n  <stack frame>"
    assert set(payload) == SHARED_FIELDS | {"event_id", "exception", "stack"}


def test_extra_fields_from_real_logger_call_are_preserved() -> None:
    with _captured("app.test") as stream:
        logging.getLogger("app.test").info("handled", extra={"path": "/api/healthz"})
    (payload,) = _payloads(stream)
    assert payload["path"] == "/api/healthz"
    assert set(payload) == SHARED_FIELDS | {"path"}


def test_core_keys_cannot_be_overwritten_by_extra() -> None:
    # "message"/"asctime" are omitted: stdlib logging itself raises
    # KeyError for extra= overwrites of those two, and the formatter
    # builds the payload fresh regardless.
    spoof = {
        "service": "evil",
        "version": "0.0.0",
        "timestamp": "1970-01-01T00:00:00Z",
        "level": "BOGUS",
        "logger": "bogus.logger",
        "trace_id": "spoofed-trace",
        "request_id": "spoofed-outside-request",
    }
    with _captured("app.test") as stream:
        logging.getLogger("app.test").info("probe", extra=dict(spoof))
    (payload,) = _payloads(stream)
    assert "trace_id" not in payload
    assert "request_id" not in payload
    assert payload["service"] == "mcp-gateway"
    assert payload["version"] == __version__
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.test"
    assert payload["message"] == "probe"
    assert RFC3339_UTC.fullmatch(payload["timestamp"])
    assert payload["timestamp"] != "1970-01-01T00:00:00Z"

    # Inside a request the bound ids win over spoofed extras.
    trace_token = trace_id_var.set("bound-trace")
    request_token = request_id_var.set("bound-corr")
    try:
        with _captured("app.test") as stream:
            logging.getLogger("app.test").info("probe", extra=dict(spoof))
        (bound,) = _payloads(stream)
    finally:
        request_id_var.reset(request_token)
        trace_id_var.reset(trace_token)
    assert bound["trace_id"] == "bound-trace"
    assert bound["request_id"] == "bound-corr"
    assert bound["service"] == "mcp-gateway"
    assert bound["message"] == "probe"


async def test_correlation_ids_present_in_real_request_absent_outside() -> None:
    messages: list[dict] = []

    async def send(message: dict) -> None:
        messages.append(message)

    async def receive() -> dict:
        return {"type": "http.request", "body": b""}

    async def app(scope: dict, receive_: Any, send_: Any) -> None:  # noqa: ANN401
        logging.getLogger("app.test").info("handling")
        await send_({"type": "http.response.start", "status": 200, "headers": []})

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"x-trace-id", b"trace-req-1"), (b"x-request-id", b"corr-req-1")],
        "state": {},
    }
    with _captured("app.test") as stream:
        logging.getLogger("app.test").info("outside-request probe")
        await TraceIDMiddleware(app)(scope, receive, send)  # type: ignore[arg-type]
        logging.getLogger("app.test").info("outside-request probe")

    payloads = _payloads(stream)
    outside = [p for p in payloads if p["message"] == "outside-request probe"]
    assert len(outside) == 2
    assert all("trace_id" not in p and "request_id" not in p for p in outside)

    (inside,) = [p for p in payloads if p["message"] == "handling"]
    assert inside["trace_id"] == "trace-req-1"
    assert inside["request_id"] == "corr-req-1"
    assert inside["service"] == "mcp-gateway"
    assert RFC3339_UTC.fullmatch(inside["timestamp"])


def test_redaction_covers_message_extras_exception_and_urls() -> None:
    logger = logging.getLogger("app.test")
    with _captured("app.test") as stream:
        logger.info("login failed password=planted-secret-1 for user alice")
        logger.info(
            "plain",
            extra={
                "api_key": "planted-secret-2",
                "note": "token=planted-secret-3 for user alice",
            },
        )
        logger.info("postgres://gateway:planted-secret-6@db:5432/gateway refused")
        try:
            raise ValueError("db password=planted-secret-4 refused")
        except ValueError:
            logger.exception("boom Bearer planted-secret-5")
        logger.info("auth header: Authorization=planted-secret-7 done")

    output = stream.getvalue()
    for planted in (
        "planted-secret-1",
        "planted-secret-2",
        "planted-secret-3",
        "planted-secret-4",
        "planted-secret-5",
        "planted-secret-6",
        "planted-secret-7",
    ):
        assert planted not in output
    assert "[REDACTED]" in output
    # Non-secret text survives intact.
    assert "login failed" in output
    assert "user alice" in output
    payloads = _payloads(stream)
    exception_payload = next(p for p in payloads if "exception" in p)
    assert "Traceback (most recent call last)" in exception_payload["exception"]
    assert "Bearer [REDACTED]" in exception_payload["message"]
    note_payload = next(p for p in payloads if p["message"] == "plain")
    assert note_payload["api_key"] == "[REDACTED]"
    assert note_payload["note"] == "token=[REDACTED] for user alice"


def test_redact_text_quoted_and_url_patterns() -> None:
    assert redact_text("connect postgres://user:hunter2@db/app") == (
        "connect postgres://user:[REDACTED]@db/app"
    )
    assert "hunter2" not in redact_text('value "my token is hunter2" end')
    assert redact_text("short 'identifier' stays") == "short 'identifier' stays"


def test_setup_token_exemption_is_scoped_to_the_bootstrap_emission() -> None:
    # Scoped exemption: ONLY the real emission (logger
    # app.auth.bootstrap + exact template, the single call site
    # in auth/bootstrap.py) survives redaction, because the operator
    # retrieves the first-admin token by grepping the logs and it
    # rotates per boot / dies at setup completion.
    with _captured("app.auth.bootstrap") as stream:
        logging.getLogger("app.auth.bootstrap").warning(_BOOTSTRAP_TEMPLATE, "tok-bootstrap-1")
    assert "setup_token=tok-bootstrap-1" in stream.getvalue()

    # Same template from any other logger: redacts (no *_token= gap).
    with _captured("app.test") as stream:
        logging.getLogger("app.test").warning(_BOOTSTRAP_TEMPLATE, "tok-bootstrap-1")
    assert "tok-bootstrap-1" not in stream.getvalue()
    assert "setup_token=[REDACTED]" in stream.getvalue()

    # Bootstrap logger but a different template riding other_token=: both go.
    with _captured("app.auth.bootstrap") as stream:
        logging.getLogger("app.auth.bootstrap").warning(
            "setup_token=%s other_token=%s", "tok1", "tok2"
        )
    output = stream.getvalue()
    assert "tok1" not in output
    assert "tok2" not in output
    assert "other_token=[REDACTED]" in output


def test_otel_fields_present_only_for_valid_trace_context() -> None:
    formatter = JsonFormatter()

    # The logging instrumentor stamps placeholders outside a span;
    # they are omitted like an unbound trace_id.
    zeroed = _record()
    zeroed.otelTraceID = "0"
    zeroed.otelSpanID = "0"
    zeroed.otelTraceSampled = False
    zeroed.otelServiceName = "mcp-gateway"
    payload = json.loads(formatter.format(zeroed))
    assert set(payload) == SHARED_FIELDS

    # A valid span context stamped by the instrumentor is preserved.
    traced = _record()
    traced.otelTraceID = "0af7651916cd43dd8448eb211c80319c"
    traced.otelSpanID = "b9c7c989b97918e1"
    traced.otelTraceSampled = True
    traced.otelServiceName = "mcp-gateway"
    payload = json.loads(formatter.format(traced))
    assert payload["otelTraceID"] == "0af7651916cd43dd8448eb211c80319c"
    assert payload["otelSpanID"] == "b9c7c989b97918e1"
    assert payload["otelTraceSampled"] is True
    assert payload["otelServiceName"] == "mcp-gateway"
    assert set(payload) == SHARED_FIELDS | {
        "otelTraceID",
        "otelSpanID",
        "otelTraceSampled",
        "otelServiceName",
    }


def test_configure_logging_is_idempotent_and_keeps_other_handlers() -> None:
    root = logging.getLogger()
    sentinel = logging.StreamHandler(io.StringIO())
    root.addHandler(sentinel)
    try:
        configure_logging("INFO")
        configure_logging("DEBUG")
        assert sentinel in root.handlers
        installed = [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]
        assert installed
    finally:
        root.removeHandler(sentinel)
        configure_logging("INFO")


def test_configure_logging_applies_level_to_root_and_uvicorn_loggers() -> None:
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {name: logging.getLogger(name).level for name in names}
    try:
        configure_logging("DEBUG")
        for name in names:
            assert logging.getLogger(name).level == logging.DEBUG, name
    finally:
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)


def test_install_json_logging_jsonifies_uvicorn_handlers() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    saved_handlers = list(access_logger.handlers)
    saved_level = access_logger.level
    access_logger.handlers = [handler]
    access_logger.setLevel(logging.INFO)
    try:
        install_json_logging()
        assert isinstance(handler.formatter, JsonFormatter)
        assert any(isinstance(f, TraceIDFilter) for f in handler.filters)
        assert any(isinstance(f, RedactionFilter) for f in handler.filters)
        access_logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/healthz", "1.1", 200)
    finally:
        access_logger.handlers = saved_handlers
        access_logger.setLevel(saved_level)
    (payload,) = _payloads(stream)
    assert payload["logger"] == "uvicorn.access"
    assert payload["service"] == "mcp-gateway"
    assert "GET /healthz HTTP/1.1" in payload["message"]
    assert payload["message"].endswith("200")


def test_uvicorn_log_config_dictconfig_installs_json_handlers() -> None:
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {
        name: (
            list(logging.getLogger(name).handlers),
            list(logging.getLogger(name).filters),
            logging.getLogger(name).level,
            logging.getLogger(name).propagate,
        )
        for name in names
    }
    try:
        logging.config.dictConfig(uvicorn_log_config())
        for name in names:
            logger = logging.getLogger(name)
            for handler in logger.handlers:
                assert isinstance(handler.formatter, JsonFormatter)
                assert any(isinstance(f, RedactionFilter) for f in handler.filters)
        access_handlers = logging.getLogger("uvicorn.access").handlers
        assert access_handlers
        # Uvicorn's Config injects use_colors into default/access
        # formatter dicts when colour is explicit; ours must tolerate it.
        assert isinstance(JsonFormatter(use_colors=None), JsonFormatter)
    finally:
        for name, (handlers, filters, level, propagate) in saved.items():
            logger = logging.getLogger(name)
            logger.handlers = handlers
            logger.filters = filters
            logger.setLevel(level)
            logger.propagate = propagate


def test_configure_logging_writes_json_lines(
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure_logging("INFO")
    with caplog.at_level(logging.INFO, logger="app.test"):
        logging.getLogger("app.test").info("configured line", extra={"k": 1})
    records = [r for r in caplog.records if r.getMessage() == "configured line"]
    assert records
    payload = json.loads(JsonFormatter().format(records[-1]))
    assert payload["message"] == "configured line"
    assert payload["k"] == 1
    assert set(payload) == SHARED_FIELDS | {"k"}


def test_formatter_and_logging_install_are_thin_quoin_web_subclasses() -> None:
    assert issubclass(JsonFormatter, quoin_web.JsonFormatter)
    assert quoin_web.CORE_KEYS <= CORE_KEYS
    assert {"trace_id", "otelTraceID", "otelSpanID", "otelTraceSampled", "otelServiceName"} <= (
        CORE_KEYS
    )
    assert logging_config.MANAGED_LOGGERS is quoin_web.MANAGED_LOGGERS
    assert isinstance(JsonFormatter(), quoin_web.JsonFormatter)
    # Shared formatter/filter defaults carry the host redaction policy and
    # setup-token exemption, not quoin-web's bare default policy.
    assert JsonFormatter()._policy is REDACTION_POLICY
    assert RedactionFilter()._policy is REDACTION_POLICY


def test_formatter_parity_with_shared_formatter_without_gateway_trace_fields() -> None:
    record = _record(msg="hello %s", args=("world",))
    record.created = 1700000000.123
    record.event_id = "evt-1"
    host = json.loads(JsonFormatter().format(record))
    shared = json.loads(
        quoin_web.JsonFormatter(
            service=SERVICE,
            version=__version__,
            policy=REDACTION_POLICY,
            core_keys=CORE_KEYS,
        ).format(record)
    )
    shared.pop("request_id", None)  # absent in this record
    assert host == shared


def test_configure_logging_uses_shared_handler_with_host_formatter() -> None:
    handler = configure_logging("INFO")
    assert getattr(handler, "_quoin_web_handler", False) is True
    assert isinstance(handler.formatter, JsonFormatter)
    assert any(isinstance(f, TraceIDFilter) for f in handler.filters)
    assert any(isinstance(f, RedactionFilter) for f in handler.filters)
