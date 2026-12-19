"""Read-stream closure signal for the downstream connection lifecycle.

The MCP dispatcher stops silently on EOF; the manager races the proxy's
closed event against a deliberate stop so a dead stdio child is torn down and
retried even with the heartbeat watchdog disabled.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_gateway.mcps import connection as connection_module
from mcp_gateway.mcps.connection import McpConnection, _ClosingReadStream
from mcp_gateway.mcps.primitives import PrimitivesCapture
from mcp_gateway.mcps.runtime import ContainerConfig


class _Stream:
    def __init__(self, items: list[Any], *, last_context: Any = None) -> None:
        self._items = items
        self.last_context = last_context

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        return None

    def __aiter__(self) -> _Stream:
        return self

    def _next(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def __anext__(self) -> Any:
        return self._next()

    async def receive(self) -> Any:
        return self._next()

    async def aclose(self) -> None:
        return None


async def test_watcher_forwards_items_and_signals_on_eof() -> None:
    closed = asyncio.Event()
    watched = _ClosingReadStream(_Stream([1, 2]), closed)

    async with watched:
        assert await watched.__anext__() == 1
        assert not closed.is_set()
        assert await watched.__anext__() == 2
        assert not closed.is_set()
        with pytest.raises(StopAsyncIteration):
            await watched.__anext__()

    assert closed.is_set()


async def test_watcher_signals_on_stream_failure() -> None:
    closed = asyncio.Event()
    watched = _ClosingReadStream(_Stream([RuntimeError("connection lost")]), closed)

    with pytest.raises(RuntimeError, match="connection lost"):
        async for _item in watched:
            pass

    assert closed.is_set()


async def test_watcher_receive_proxies_and_signals_on_end() -> None:
    closed = asyncio.Event()
    watched = _ClosingReadStream(_Stream([7]), closed)

    assert await watched.receive() == 7
    assert not closed.is_set()
    with pytest.raises(StopAsyncIteration):
        await watched.receive()

    assert closed.is_set()


def test_watcher_delegates_last_context() -> None:
    watched = _ClosingReadStream(_Stream([], last_context="sender-ctx"), asyncio.Event())
    assert watched.last_context == "sender-ctx"
    assert _ClosingReadStream(_Stream([]), asyncio.Event()).last_context is None


# -- connect() wiring -------------------------------------------------------


class _Runtime:
    async def ensure_image(self, cfg: ContainerConfig) -> None:
        return None


class _WiringConnection(McpConnection):
    def __init__(self, stream: _Stream) -> None:
        super().__init__(
            runtime=_Runtime(),  # type: ignore[arg-type]
            cfg=ContainerConfig(image="example/mcp"),
            name="wiring",
            skip_preflight=True,
        )
        self._stream = stream

    @asynccontextmanager
    async def _open_transport(self) -> Any:
        yield self._stream, object()


_captured: dict[str, Any] = {}


class _FakeClientSession:
    protocol_version = "2026-07-28"

    def __init__(self, read_stream: Any, write_stream: Any, **kwargs: Any) -> None:
        _captured["read"] = read_stream

    async def __aenter__(self) -> _FakeClientSession:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        return None

    async def discover(self) -> Any:
        return SimpleNamespace()

    async def list_tools(self) -> Any:
        return SimpleNamespace(tools=[], ttl_ms=None, cache_scope=None)


async def test_connect_wires_the_read_stream_watcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dropping the proxy (or the closed event) from connect() must fail here."""
    _captured.clear()
    monkeypatch.setattr(connection_module, "ClientSession", _FakeClientSession)

    async def fake_capture(session: Any) -> PrimitivesCapture:
        return PrimitivesCapture()

    monkeypatch.setattr(connection_module, "capture_primitives", fake_capture)
    conn = _WiringConnection(_Stream([1]))

    async with conn.connect() as result:
        watched = _captured["read"]
        assert isinstance(watched, _ClosingReadStream)
        assert result.closed is not None
        assert not result.closed.is_set()
        assert await watched.__anext__() == 1
        with pytest.raises(StopAsyncIteration):
            await watched.__anext__()
        assert result.closed.is_set()
