"""Trace-id middleware: ContextVar + filter replaces the factory swap."""

from __future__ import annotations

import asyncio
import logging
import uuid

from mcp_gateway.middleware.trace_id import (
    TraceIDFilter,
    TraceIDMiddleware,
    get_current_trace_id,
    install_trace_id_filter,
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
