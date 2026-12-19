"""Read-stream closure signal for the downstream connection lifecycle.

The MCP dispatcher stops silently on EOF; the manager races the proxy's
closed event against a deliberate stop so a dead stdio child is torn down and
retried even with the heartbeat watchdog disabled.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from mcp_gateway.mcps.connection import _ClosingReadStream


class _Stream:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        return None

    def __aiter__(self) -> _Stream:
        return self

    async def __anext__(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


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
