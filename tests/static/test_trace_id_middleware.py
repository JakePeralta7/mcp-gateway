"""Trace-id middleware: ContextVar + filter replaces the factory swap."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

import pytest
import quoin_web

from app.middleware import trace_id as trace_id_module
from app.middleware.trace_id import (
    TraceIDFilter,
    TraceIDMiddleware,
    get_current_request_id,
    get_current_trace_id,
    install_trace_id_filter,
    request_id_var,
    trace_id_var,
)


class _CaptureHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _test_logger() -> tuple[logging.Logger, _CaptureHandler]:
    handler = _CaptureHandler()
    handler.addFilter(TraceIDFilter())
    logger = logging.getLogger(f"tests.trace_id.{uuid.uuid4().hex}")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    return logger, handler


def _scope(headers: list[tuple[bytes, bytes]]) -> dict:
    return {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
        "state": {},
    }


async def _run(trace_id: str, app) -> tuple[dict, list[dict]]:  # noqa: ANN202
    messages: list[dict] = []

    async def send(message: dict) -> None:
        messages.append(message)

    async def receive() -> dict:
        return {"type": "http.request", "body": b""}

    scope = _scope([(b"x-trace-id", trace_id.encode())])
    await TraceIDMiddleware(app)(scope, receive, send)
    return scope, messages


async def _run_with_headers(headers: list[tuple[bytes, bytes]], app) -> tuple[dict, list[dict]]:  # noqa: ANN202
    messages: list[dict] = []

    async def send(message: dict) -> None:
        messages.append(message)

    async def receive() -> dict:
        return {"type": "http.request", "body": b""}

    scope = _scope(headers)
    await TraceIDMiddleware(app)(scope, receive, send)
    return scope, messages


def _response_header_values(messages: list[dict], name: bytes) -> list[bytes]:
    return [value for key, value in messages[0]["headers"] if key.lower() == name]


def test_trace_filter_stamps_from_context_var_and_clears_outside() -> None:
    logger, handler = _test_logger()
    token = trace_id_var.set("trace-123")
    try:
        logger.info("inside")
    finally:
        trace_id_var.reset(token)
    logger.info("outside")
    assert [getattr(record, "trace_id", None) for record in handler.records] == [
        "trace-123",
        "",
    ]


def test_install_trace_id_filter_attaches_to_root_handler() -> None:
    root = logging.getLogger()
    handler = _CaptureHandler()
    root.addHandler(handler)
    try:
        installed = install_trace_id_filter()
        assert installed in handler.filters
        assert installed in root.filters
    finally:
        root.removeHandler(handler)
        handler.removeFilter(installed)
        root.removeFilter(installed)


async def test_middleware_sets_state_var_header_and_log_record() -> None:
    logger, handler = _test_logger()
    factory_before = logging.getLogRecordFactory()

    async def app(scope, receive, send) -> None:  # noqa: ANN202
        assert scope["state"]["trace_id"] == "trace-abc"
        assert get_current_trace_id() == "trace-abc"
        assert logging.getLogRecordFactory() is factory_before
        logger.info("handling")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    scope, messages = await _run("trace-abc", app)
    assert scope["state"]["trace_id"] == "trace-abc"
    assert get_current_trace_id() == ""
    assert logging.getLogRecordFactory() is factory_before
    assert handler.records[0].trace_id == "trace-abc"
    start_headers = dict(messages[0]["headers"])
    assert start_headers[b"x-trace-id"] == b"trace-abc"


async def test_middleware_generates_trace_id_when_header_missing() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    messages: list[dict] = []

    async def send(message: dict) -> None:
        messages.append(message)

    async def receive() -> dict:
        return {"type": "http.request", "body": b""}

    scope = _scope([])
    await TraceIDMiddleware(app)(scope, receive, send)
    generated = scope["state"]["trace_id"]
    assert len(generated) == 32
    assert dict(messages[0]["headers"])[b"x-trace-id"].decode() == generated


async def test_concurrent_requests_do_not_cross_stamp_records() -> None:
    logger, handler = _test_logger()
    arrived = 0
    both_inside = asyncio.Event()

    def make_app(label: str):  # noqa: ANN202
        async def app(scope, receive, send) -> None:
            nonlocal arrived
            arrived += 1
            if arrived == 2:
                both_inside.set()
            await both_inside.wait()
            logger.info(label)
            await send({"type": "http.response.start", "status": 200, "headers": []})

        return app

    async def run_one(trace_id: str) -> None:
        await _run(trace_id, make_app(trace_id))

    factory_before = logging.getLogRecordFactory()
    await asyncio.gather(run_one("trace-one"), run_one("trace-two"))
    assert logging.getLogRecordFactory() is factory_before
    by_message = {record.getMessage(): record.trace_id for record in handler.records}
    assert by_message == {"trace-one": "trace-one", "trace-two": "trace-two"}


async def test_request_id_echoed_when_provided() -> None:
    logger, handler = _test_logger()

    async def app(scope, receive, send) -> None:  # noqa: ANN202
        assert scope["state"]["request_id"] == "corr-123"
        assert get_current_request_id() == "corr-123"
        logger.info("handling")
        await send({"type": "http.response.start", "status": 200, "headers": []})

    scope, messages = await _run_with_headers([(b"x-request-id", b"corr-123")], app)
    assert scope["state"]["request_id"] == "corr-123"
    assert get_current_request_id() == ""
    assert _response_header_values(messages, b"x-request-id") == [b"corr-123"]
    assert handler.records[0].request_id == "corr-123"


async def test_request_id_generated_when_absent() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    generated: list[str] = []
    for _ in range(2):
        scope, messages = await _run_with_headers([], app)
        request_id = scope["state"]["request_id"]
        assert str(uuid.UUID(request_id)) == request_id
        assert _response_header_values(messages, b"x-request-id") == [request_id.encode()]
        generated.append(request_id)
    assert generated[0] != generated[1]


async def test_blank_request_id_generates_uuid() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    scope, messages = await _run_with_headers([(b"x-request-id", b"   ")], app)
    request_id = scope["state"]["request_id"]
    assert str(uuid.UUID(request_id)) == request_id
    assert _response_header_values(messages, b"x-request-id") == [request_id.encode()]


async def test_request_id_echoed_on_error_response() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b'{"detail": "missing"}'})

    _scope, messages = await _run_with_headers([(b"x-request-id", b"corr-err")], app)
    assert messages[0]["status"] == 404
    assert _response_header_values(messages, b"x-request-id") == [b"corr-err"]
    # The established alternate-header fallback still drives trace_id.
    assert _response_header_values(messages, b"x-trace-id") == [b"corr-err"]


async def test_unhandled_exception_500_carries_request_id() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        raise RuntimeError("boom")

    messages: list[dict] = []

    async def send(message: dict) -> None:
        messages.append(message)

    async def receive() -> dict:
        return {"type": "http.request", "body": b""}

    scope = _scope([(b"x-request-id", b"corr-500")])
    with pytest.raises(RuntimeError, match="boom"):
        await TraceIDMiddleware(app)(scope, receive, send)
    assert messages[0]["status"] == 500
    assert _response_header_values(messages, b"x-request-id") == [b"corr-500"]
    assert _response_header_values(messages, b"x-trace-id") == [b"corr-500"]
    body = json.loads(messages[1]["body"])
    assert body["status"] == 500
    assert body["code"] == "internal_error"
    assert body["detail"] == "internal server error"
    assert body["request_id"] == "corr-500"
    assert body["instance"] == "/"
    assert dict(messages[0]["headers"])[b"content-type"] == b"application/problem+json"
    assert get_current_request_id() == ""


async def test_downstream_request_id_header_is_replaced_not_duplicated() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"x-request-id", b"downstream-request"),
                    (b"x-trace-id", b"downstream-trace"),
                ],
            }
        )

    _scope, messages = await _run_with_headers(
        [(b"x-request-id", b"corr-wins"), (b"x-trace-id", b"trace-wins")], app
    )
    assert _response_header_values(messages, b"x-request-id") == [b"corr-wins"]
    assert _response_header_values(messages, b"x-trace-id") == [b"trace-wins"]


async def test_request_id_does_not_leak_between_or_after_requests() -> None:
    logger, handler = _test_logger()

    def make_app(label: str):  # noqa: ANN202
        async def app(scope, receive, send) -> None:
            logger.info(label)
            await send({"type": "http.response.start", "status": 200, "headers": []})

        return app

    await _run_with_headers([(b"x-request-id", b"corr-first")], make_app("first"))
    assert get_current_request_id() == ""
    logger.info("outside")
    await _run_with_headers([(b"x-request-id", b"corr-second")], make_app("second"))

    by_message = {record.getMessage(): record for record in handler.records}
    assert by_message["first"].request_id == "corr-first"
    assert by_message["second"].request_id == "corr-second"
    assert "request_id" not in by_message["outside"].__dict__


async def test_concurrent_requests_do_not_cross_stamp_request_ids() -> None:
    logger, handler = _test_logger()
    arrived = 0
    both_inside = asyncio.Event()

    def make_app(label: str):  # noqa: ANN202
        async def app(scope, receive, send) -> None:
            nonlocal arrived
            arrived += 1
            if arrived == 2:
                both_inside.set()
            await both_inside.wait()
            logger.info(label)
            await send({"type": "http.response.start", "status": 200, "headers": []})

        return app

    async def run_one(request_id: str) -> None:
        await _run_with_headers([(b"x-request-id", request_id.encode())], make_app(request_id))

    await asyncio.gather(run_one("corr-one"), run_one("corr-two"))
    by_message = {record.getMessage(): record.request_id for record in handler.records}
    assert by_message == {"corr-one": "corr-one", "corr-two": "corr-two"}


async def test_mcp_session_id_still_drives_trace_id() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    scope, messages = await _run_with_headers([(b"mcp-session-id", b"sess-1")], app)
    assert scope["state"]["trace_id"] == "sess-1"
    assert _response_header_values(messages, b"x-trace-id") == [b"sess-1"]
    request_id = scope["state"]["request_id"]
    assert str(uuid.UUID(request_id)) == request_id


async def test_trace_and_request_ids_resolve_independently() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    scope, messages = await _run_with_headers(
        [
            (b"x-trace-id", b"trace-1"),
            (b"mcp-session-id", b"sess-1"),
            (b"x-request-id", b"corr-1"),
        ],
        app,
    )
    assert scope["state"]["trace_id"] == "trace-1"
    assert scope["state"]["request_id"] == "corr-1"
    assert _response_header_values(messages, b"x-trace-id") == [b"trace-1"]
    assert _response_header_values(messages, b"x-request-id") == [b"corr-1"]


def test_request_id_filter_stamps_only_when_bound() -> None:
    logger, handler = _test_logger()
    token = request_id_var.set("corr-unit")
    try:
        logger.info("inside")
    finally:
        request_id_var.reset(token)
    logger.info("outside")
    inside, outside = handler.records
    assert inside.request_id == "corr-unit"
    assert "request_id" not in outside.__dict__
    assert outside.trace_id == ""


def test_request_id_filter_drops_prestamped_none_outside_request() -> None:
    logger, handler = _test_logger()
    logger.info("prestamped", extra={"request_id": None})
    assert "request_id" not in handler.records[0].__dict__


def test_shared_quoin_web_request_id_primitives_are_adopted() -> None:
    assert trace_id_module.request_id_var is quoin_web.request_id_var
    assert trace_id_module.get_current_request_id is not None
    assert issubclass(TraceIDFilter, quoin_web.RequestIdFilter)
    assert issubclass(TraceIDMiddleware, quoin_web.RequestIdMiddleware)
    assert trace_id_var is not quoin_web.request_id_var
    assert trace_id_var.get() is None


async def test_invalid_or_oversized_request_id_is_replaced_by_shared_policy() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    for raw in (b"corr/with/slash", b"x" * 200, b"corr with spaces"):
        scope, messages = await _run_with_headers([(b"x-request-id", raw)], app)
        request_id = scope["state"]["request_id"]
        # quoin-web's bounded validator generates a fresh UUID instead of
        # echoing an unsafe/unbounded client value into headers and logs.
        assert str(uuid.UUID(request_id)) == request_id
        assert _response_header_values(messages, b"x-request-id") == [request_id.encode()]
        assert request_id.encode() != raw


async def test_trace_id_fallback_keeps_raw_x_request_id_while_request_id_is_bounded() -> None:
    """Bounded validation applies only to request_id; trace_id stays raw."""

    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    raw = b"corr/with/slash"
    scope, messages = await _run_with_headers([(b"x-request-id", raw)], app)
    assert scope["state"]["trace_id"] == "corr/with/slash"
    assert _response_header_values(messages, b"x-trace-id") == [raw]
    request_id = scope["state"]["request_id"]
    assert str(uuid.UUID(request_id)) == request_id
    assert _response_header_values(messages, b"x-request-id") == [request_id.encode()]


async def test_explicit_x_trace_id_is_echoed_verbatim() -> None:
    async def app(scope, receive, send) -> None:  # noqa: ANN202
        await send({"type": "http.response.start", "status": 200, "headers": []})

    raw = b"trace/with/slash"
    scope, messages = await _run_with_headers([(b"x-trace-id", raw)], app)
    assert scope["state"]["trace_id"] == "trace/with/slash"
    assert _response_header_values(messages, b"x-trace-id") == [raw]
    request_id = scope["state"]["request_id"]
    assert str(uuid.UUID(request_id)) == request_id
