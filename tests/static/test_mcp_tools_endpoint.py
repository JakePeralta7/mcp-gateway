"""Static endpoint coverage for the lease-gated admin MCP tool inventory.

Fabricated request, db and manager only: no database, Docker or network.
"""

from __future__ import annotations

from types import SimpleNamespace

import mcp.types as types

from mcp_gateway.api.mcps import list_mcp_tools


class _Db:
    def __init__(self, mcp: object) -> None:
        self._mcp = mcp

    async def execute(self, _stmt: object) -> SimpleNamespace:
        return SimpleNamespace(scalar_one_or_none=lambda: self._mcp)


class _Manager:
    def __init__(self, handle: object, *, owner: bool) -> None:
        self._handle = handle
        self._owner = owner

    def handle(self, _mcp_id: int) -> object:
        return self._handle

    def connected_handles(self) -> list[object]:
        return [self._handle] if self._owner else []


def _mcp(*, enabled: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        name="github",
        workspace_id=1,
        workspace=SimpleNamespace(name="Support"),
        enabled=enabled,
    )


def _request(manager: _Manager) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(manager=manager)))


def _handle() -> SimpleNamespace:
    return SimpleNamespace(
        connected=True,
        status="connected",
        error=None,
        diagnostic_message=None,
        tools=[
            types.Tool(name="b_tool", input_schema={"type": "object"}),
            types.Tool(name="a_tool", input_schema={"type": "object"}),
        ],
    )


async def _call(manager: _Manager, mcp: SimpleNamespace | None = None):
    return await list_mcp_tools(
        7,
        _request(manager),
        _Db(mcp or _mcp()),
        include_schema=False,
        tool=None,
        limit=50,
        offset=0,
    )


async def test_lease_owner_reports_the_connected_handle() -> None:
    out = await _call(_Manager(_handle(), owner=True))
    assert out.connected is True
    assert out.status == "connected"
    assert out.reason is None
    assert [tool.name for tool in out.tools] == ["a_tool", "b_tool"]


async def test_non_owner_never_reports_a_stale_handle_as_current() -> None:
    out = await _call(_Manager(_handle(), owner=False))
    assert out.connected is False
    assert out.status == "registered"
    assert out.tools == []
    assert out.total == 0
    assert "another gateway replica" in (out.reason or "")


async def test_non_owner_disabled_mcp_keeps_the_disabled_reason() -> None:
    out = await _call(_Manager(_handle(), owner=False), mcp=_mcp(enabled=False))
    assert out.connected is False
    assert out.status == "disabled"
    assert out.reason == "MCP is disabled by an admin."
