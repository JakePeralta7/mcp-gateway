"""Per-session tools/list_changed emission (T27b).

Fakes at the existing seams (fake manager + fake DB factory + monkeypatched
grant resolution, as in test_tools_list.py). Sessions are fake
``ServerSession`` stand-ins recording ``send_tool_list_changed`` calls;
the manager's single hook seam is the captured registration callback.
The real SDK sender surface is pinned separately in
test_fastmcp_contract.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest
from mcp.types import ToolListChangedNotification

from app.mcps.connection import McpConnection
from app.mcps.manager import McpManager
from app.proxy import gatekeeper as gatekeeper_module
from app.proxy import gateway_server as gateway_server_module
from app.proxy.gateway_server import GatewayServer
from app.proxy.rbac import AgentPrincipal, Grant
from app.proxy.settings import ProxySettings

LEGACY = "2025-11-25"
MODERN = "2026-07-28"

_PRINCIPAL_A = AgentPrincipal(agent_id=5, agent_name="a", workspace_id=1)
_PRINCIPAL_B = AgentPrincipal(agent_id=6, agent_name="b", workspace_id=1)


def _tool(name: str) -> types.Tool:
    return types.Tool(name=name, description=name, input_schema={"type": "object"})


def _handle(mcp_id: int, slug: str, tools: list[types.Tool]) -> SimpleNamespace:
    return SimpleNamespace(
        mcp=SimpleNamespace(id=mcp_id, workspace_id=1, name=slug),
        tools=list(tools),
        ws_slug="ws",
        slug=slug,
    )


class _FakeCtx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeFactory:
    def __call__(self) -> _FakeCtx:
        return _FakeCtx()


class _FakeManager:
    """Connected-handle fake that captures the tools-changed hook."""

    def __init__(self, handles: list[Any]) -> None:
        self.handles = list(handles)
        self.hook: Any = None

    def connected_handles(self) -> list[Any]:
        return list(self.handles)

    def set_tools_changed_hook(self, hook: Any) -> None:
        self.hook = hook

    def fire_tools_changed(self) -> None:
        assert self.hook is not None
        self.hook()


class _FakeServerSession:
    """Stand-in for the SDK per-request ServerSession proxy."""

    def __init__(self, session_id: str, *, fail: bool = False) -> None:
        self._connection = SimpleNamespace(session_id=session_id)
        self.fail = fail
        self.attempts = 0
        self.sends = 0

    async def send_tool_list_changed(self) -> None:
        self.attempts += 1
        if self.fail:
            raise RuntimeError("session send failed")
        self.sends += 1


def _ctx(session: _FakeServerSession, *, protocol_version: str = LEGACY) -> Any:
    return SimpleNamespace(session=session, protocol_version=protocol_version)


def _gateway(
    monkeypatch: pytest.MonkeyPatch,
    handles: list[Any],
    *,
    grants: dict[int, Grant],
    exposure: dict[int, str] | None = None,
    settings: ProxySettings | None = None,
    window: float = 0.0,
) -> tuple[GatewayServer, _FakeManager]:
    agents = {
        agent_id: SimpleNamespace(
            id=agent_id,
            name="agent",
            workspace_id=1,
            policies=[],
            tool_exposure_mode=(exposure or {}).get(agent_id),
        )
        for agent_id in grants
    }

    async def _fake_agent(db: Any, agent_id: int) -> Any:
        return agents.get(agent_id)

    async def _fake_grant(db: Any, agent_row: Any, reader: Any = None) -> Grant:
        return grants[agent_row.id]

    monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _fake_agent)
    monkeypatch.setattr(gatekeeper_module, "resolve_grant", _fake_grant)
    manager = _FakeManager(handles)
    server = GatewayServer(
        manager,  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        settings=settings or ProxySettings(),
        cursor_key=b"test-cursor-key",
        list_changed_coalesce_window_seconds=window,
    )
    return server, manager


def _grant(agent_id: int, mcp_ids: list[int]) -> Grant:
    return Grant(
        agent_id=agent_id,
        agent_name="agent",
        allowed=frozenset({(mid, "*") for mid in mcp_ids}),
    )


@pytest.fixture
def principal() -> Iterator[None]:
    token = gateway_server_module.current_principal.set(_PRINCIPAL_A)
    yield
    gateway_server_module.current_principal.reset(token)


async def _list(server: GatewayServer, principal: AgentPrincipal, session: Any) -> Any:
    token = gateway_server_module.current_principal.set(principal)
    try:
        return await server._list_tools(_ctx(session), None)
    finally:
        gateway_server_module.current_principal.reset(token)


async def test_tool_added_notifies_session_once(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _FakeServerSession("s1")
    await _list(server, _PRINCIPAL_A, session)

    handle.tools.append(_tool("two"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 1

    # A repeated tick with an unchanged visible set stays silent.
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 1


async def test_tool_removed_and_renamed_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(1, "alpha", [_tool("one"), _tool("two")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _FakeServerSession("s1")
    await _list(server, _PRINCIPAL_A, session)

    handle.tools = [_tool("one")]
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 1

    # Rename = remove + add under the namespaced-visible-set diff.
    handle.tools = [_tool("one_renamed")]
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 2


async def test_noop_hook_does_not_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _FakeServerSession("s1")
    await _list(server, _PRINCIPAL_A, session)

    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 0


async def test_other_agent_tool_change_does_not_notify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _handle(1, "alpha", [_tool("one")])
    beta = _handle(2, "beta", [_tool("x")])
    server, manager = _gateway(
        monkeypatch,
        [alpha, beta],
        grants={5: _grant(5, [1]), 6: _grant(6, [2])},
    )
    session_a = _FakeServerSession("sa")
    session_b = _FakeServerSession("sb")
    await _list(server, _PRINCIPAL_A, session_a)
    await _list(server, _PRINCIPAL_B, session_b)

    beta.tools.append(_tool("y"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session_b.sends == 1
    # A's visible set never contained beta's tools: no spurious ping, and
    # no timing leak about the other agent's catalog.
    assert session_a.sends == 0


async def test_search_mode_hidden_tool_change_does_not_notify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(1, "alpha", [_tool("hidden_one")])
    server, manager = _gateway(
        monkeypatch,
        [handle],
        grants={5: _grant(5, [1])},
        exposure={5: "search"},
    )
    session = _FakeServerSession("s1")
    result = await _list(server, _PRINCIPAL_A, session)
    # Search mode lists only the synthetics: that (unchanged) set is the
    # baseline, so catalog churn behind search stays silent by design.
    assert [t.name for t in result.tools] == ["gateway__call_tool", "gateway__search_tools"]

    handle.tools.append(_tool("hidden_two"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 0


async def test_burst_coalesces_to_one_notification(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, window=0.05)
    session = _FakeServerSession("s1")
    await _list(server, _PRINCIPAL_A, session)

    for i in range(5):
        handle.tools.append(_tool(f"extra_{i}"))
        manager.fire_tools_changed()
        await asyncio.sleep(0)
    await server.flush_list_changed_notifications()
    assert session.sends == 1


async def test_refetch_before_flush_suppresses_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, window=0.05)
    session = _FakeServerSession("s1")
    await _list(server, _PRINCIPAL_A, session)

    handle.tools.append(_tool("two"))
    manager.fire_tools_changed()
    # The client refetched on its own inside the window: the pending
    # check now diffs against the fresh baseline and stays silent.
    await _list(server, _PRINCIPAL_A, session)
    await server.flush_list_changed_notifications()
    assert session.sends == 0


async def test_failed_send_isolated_and_entry_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    broken = _FakeServerSession("broken", fail=True)
    healthy = _FakeServerSession("healthy")
    await _list(server, _PRINCIPAL_A, broken)
    await _list(server, _PRINCIPAL_A, healthy)

    handle.tools.append(_tool("two"))
    manager.fire_tools_changed()  # must not raise into the manager seam
    await server.flush_list_changed_notifications()
    assert healthy.sends == 1
    assert broken.attempts == 1
    # The broken entry was dropped, not retried on every later tick.
    assert server._list_changed.session_count == 1

    handle.tools.append(_tool("three"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert healthy.sends == 2
    assert broken.attempts == 1


async def test_call_only_session_baselines_silently_then_notifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _FakeServerSession("s1")
    # Registration from a tools/call carries no baseline: the first
    # detected change only establishes it (nothing stale to invalidate),
    # later changes notify normally.
    server._register_primitive_session(server._tool_serving, _ctx(session), _PRINCIPAL_A)

    handle.tools.append(_tool("two"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 0

    handle.tools.append(_tool("three"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 1


async def test_modern_session_publishes_only_to_own_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(1, "alpha", [_tool("one")])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1]), 6: _grant(6, [1])})
    from mcp.server.subscriptions import ToolsListChanged

    events_a: list[Any] = []
    events_b: list[Any] = []
    token = gateway_server_module.current_principal.set(_PRINCIPAL_B)
    try:
        server._list_changed_bus.subscribe(events_b.append)
    finally:
        gateway_server_module.current_principal.reset(token)
    token = gateway_server_module.current_principal.set(_PRINCIPAL_A)
    try:
        server._list_changed_bus.subscribe(events_a.append)
    finally:
        gateway_server_module.current_principal.reset(token)

    session = _FakeServerSession("modern-1")
    token = gateway_server_module.current_principal.set(_PRINCIPAL_A)
    try:
        await server._list_tools(_ctx(session, protocol_version=MODERN), None)
    finally:
        gateway_server_module.current_principal.reset(token)

    handle.tools.append(_tool("two"))
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert [type(e) for e in events_a] == [ToolsListChanged]
    assert events_b == []
    # The legacy standalone sender was not used for the modern session.
    assert session.sends == 0


async def test_trailing_change_during_blocking_provider_is_delivered() -> None:
    """A tick landing mid-recompute must not lose the trailing change.

    The provider snapshots the set, then blocks; the test mutates the
    underlying set and ticks while the first check is in flight. Without
    dirty-flag rescheduling the first check diffs its stale snapshot,
    returns silent, and the final state is never delivered.
    """
    from app.proxy.list_changed import ListChangedNotifier

    entered = asyncio.Event()
    release = asyncio.Event()
    state: dict[str, list[str]] = {"names": ["one"]}
    calls = 0

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal calls
        calls += 1
        snapshot = list(state["names"])
        if calls == 1:
            entered.set()
            await release.wait()
        return snapshot

    sent: list[int] = []

    async def _sender() -> None:
        sent.append(1)

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0)
    notifier.register("s1", _PRINCIPAL_A, _sender, visible=["one"])
    notifier.schedule_check()
    await asyncio.wait_for(entered.wait(), timeout=2)
    state["names"] = ["one", "two"]
    notifier.schedule_check()  # lands while recompute is blocked -> dirty
    release.set()
    await notifier.flush()
    assert sent == [1]
    # The follow-up check advanced the baseline: no phantom re-send.
    notifier.schedule_check()
    await notifier.flush()
    assert sent == [1]


async def test_bus_publish_for_delivers_every_genuine_publish() -> None:
    """No bus-side dedupe: a second genuine change must never be dropped.

    The notifier advances baselines before publishing, so dedupe here
    could eat a real trailing change; duplicates across same-principal
    sessions are harmless idempotent refetches.
    """
    from mcp.server.subscriptions import ToolsListChanged

    from app.proxy.list_changed import PrincipalTaggedBus

    bus = PrincipalTaggedBus(principal_provider=lambda: _PRINCIPAL_A)
    events: list[Any] = []
    bus.subscribe(events.append)
    await bus.publish_for((5, 1), ToolsListChanged())
    await bus.publish_for((5, 1), ToolsListChanged())
    assert len(events) == 2


async def test_grant_revocation_notifies_without_handle_churn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Grant-only visibility change: no handle ever moves, session notified.

    The hook fire here stands in for the end-of-reconcile fire every
    manager tick performs (covered against the real manager in
    test_reconcile_fires_hook_on_lease_loss); grant endpoints invalidate
    the RBAC cache immediately, so the next tick's diff sees the
    revocation -- bound: one tick interval.
    """
    handle = _handle(1, "alpha", [_tool("one")])
    grants = {5: _grant(5, [1])}
    server, manager = _gateway(monkeypatch, [handle], grants=grants)
    session = _FakeServerSession("s1")
    await _list(server, _PRINCIPAL_A, session)

    grants[5] = Grant(agent_id=5, agent_name="agent", allowed=frozenset())
    manager.fire_tools_changed()
    await server.flush_list_changed_notifications()
    assert session.sends == 1
    assert [t.name for t in handle.tools] == ["one"]  # handle untouched


async def test_stale_session_entries_are_evicted() -> None:
    """Stale session entries are evicted after the TTL; fails if dead entries accumulate."""
    from app.proxy.list_changed import ListChangedNotifier

    async def _provider(principal: AgentPrincipal) -> list[str]:
        return ["one"]

    clock = [100.0]
    notifier = ListChangedNotifier(
        _provider,
        coalesce_window_seconds=0,
        entry_ttl_seconds=0.05,
        clock=lambda: clock[0],
    )
    sends: list[int] = []

    async def _sender() -> None:
        sends.append(1)

    notifier.register("s1", _PRINCIPAL_A, _sender, visible=["one"])
    assert notifier.session_count == 1
    clock[0] += 0.06
    notifier.schedule_check()
    await notifier.flush()
    assert notifier.session_count == 0
    assert sends == []


# -- manager seam ------------------------------------------------------------


class _Runtime:
    async def remove(self, name: str) -> None:
        return None

    async def remove_volume(self, name: str) -> None:
        return None


def _real_manager() -> McpManager:
    return McpManager(runtime=_Runtime())  # type: ignore[arg-type]


def _mcp_handle(manager: McpManager, tools: list[types.Tool]) -> Any:
    from app.mcps.handle import McpHandle

    handle = McpHandle(
        mcp=SimpleNamespace(id=1, workspace_id=1, name="alpha", catalog_key=None),  # type: ignore[arg-type]
        slug="alpha",
        ws_slug="ws",
        tools=list(tools),
    )
    return handle


async def test_finalize_connected_tools_fires_hook() -> None:
    manager = _real_manager()
    calls: list[int] = []
    manager.set_tools_changed_hook(lambda: calls.append(1))
    handle = _mcp_handle(manager, [])

    await manager._connection_runner.finalize_tools(handle, [_tool("one")], {})
    assert calls == [1]
    assert [t.name for t in handle.tools] == ["one"]


async def test_reconcile_fires_hook_on_lease_loss() -> None:
    """Lease loss fires the hook even though the handle is untouched.

    Reconcile deliberately does not tear down a non-owned handle (the new
    owner adopts it), so neither _disconnect nor _finalize runs -- the
    end-of-reconcile fire (executed by every tick) is the only seam that
    sees the loss, and lease-gated visibility drops the tools.
    """
    from app.db.models import Mcp, Workspace
    from app.mcps.handle import McpHandle

    manager = _real_manager()
    calls: list[int] = []
    manager.set_tools_changed_hook(lambda: calls.append(1))
    ws = Workspace(id=1, name="ws", slug="ws")
    mcp = Mcp(
        id=1,
        workspace_id=1,
        workspace=ws,
        name="alpha",
        catalog_key="absent-catalog-key",
        container_json={"image": "example/mcp"},
        env={},
        transport="stdio",
        persistent=False,
        enabled=True,
    )
    handle = McpHandle(
        mcp=mcp,
        slug="alpha",
        ws_slug="ws",
        tools=[_tool("one")],
        status="connected",
        session=object(),  # type: ignore[arg-type]
    )
    manager._handles[mcp.id] = handle
    manager._owned_ids = {1}
    assert manager.connected_handles() == [handle]

    await manager.reconcile([mcp], owned_ids=set())
    assert calls == [1]
    # Untouched locally (no teardown), but no longer served by this replica.
    assert handle.status == "connected"
    assert manager.connected_handles() == []

    # The fire is unconditional per reconcile: a further no-change
    # reconcile fires again (the per-session diff keeps it silent).
    await manager.reconcile([mcp], owned_ids=set())
    assert calls == [1, 1]


async def test_raising_hook_never_breaks_manager() -> None:
    manager = _real_manager()

    def _boom() -> None:
        raise RuntimeError("hook exploded")

    manager.set_tools_changed_hook(_boom)
    handle = _mcp_handle(manager, [])
    await manager._connection_runner.finalize_tools(handle, [_tool("one")], {})  # no raise
    assert [t.name for t in handle.tools] == ["one"]


class _DownstreamSession:
    def __init__(self, tools: list[types.Tool]) -> None:
        self._tools = tools
        self.list_calls = 0

    async def list_tools(self) -> Any:
        self.list_calls += 1
        return SimpleNamespace(tools=list(self._tools), ttl_ms=0, cache_scope="private")


async def test_downstream_refresh_relists_and_fires_hook() -> None:
    manager = _real_manager()
    calls: list[int] = []
    manager.set_tools_changed_hook(lambda: calls.append(1))
    handle = _mcp_handle(manager, [_tool("old")])
    handle.status = "connected"
    handle.era = "modern"
    handle.session = _DownstreamSession([_tool("new_a"), _tool("new_b")])

    assert await manager._connection_runner.refresh_tools(handle) is True
    assert [t.name for t in handle.tools] == ["new_a", "new_b"]
    assert handle.list_ttl_ms == 0
    assert handle.list_cache_scope == "private"
    assert calls == [1]


async def test_downstream_refresh_skips_disconnected_handle() -> None:
    manager = _real_manager()
    handle = _mcp_handle(manager, [_tool("old")])
    handle.status = "failed"
    handle.session = _DownstreamSession([_tool("new")])
    assert await manager._connection_runner.refresh_tools(handle) is False
    assert [t.name for t in handle.tools] == ["old"]


# -- downstream notification reception ---------------------------------------


async def test_connection_handler_refreshes_only_on_tool_list_changed() -> None:
    from app.mcps.connection import StdioMcpConnection
    from app.mcps.runtime import ContainerConfig

    fired: list[int] = []
    conn = StdioMcpConnection(
        _Runtime(),  # type: ignore[arg-type]
        ContainerConfig(image="example/mcp"),
        "alpha",
        "ws",
        tools_list_changed_handler=lambda: fired.append(1),
    )
    await conn._downstream_message_handler(ToolListChangedNotification())
    assert fired == [1]

    # Other notifications and transport exceptions are ignored quietly.
    await conn._downstream_message_handler(types.ResourceListChangedNotification())
    await conn._downstream_message_handler(RuntimeError("transport fault"))
    assert fired == [1]


def test_connection_without_handler_ignores_notifications() -> None:
    from app.mcps.connection import StdioMcpConnection
    from app.mcps.runtime import ContainerConfig

    conn = StdioMcpConnection(_Runtime(), ContainerConfig(image="example/mcp"), "alpha", "ws")  # type: ignore[arg-type]
    assert conn.tools_list_changed_handler is None
    assert isinstance(conn, McpConnection)


# -- per-principal coalescing and bounded DB fan-out -------------------------


async def test_visibility_recompute_shared_by_sessions_of_one_principal() -> None:
    """Five sessions of one agent cost one DB-backed recompute, not five."""
    from app.proxy.list_changed import ListChangedNotifier

    calls = 0

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal calls
        calls += 1
        return ["one"]

    sends: list[int] = []

    async def _sender() -> None:
        sends.append(1)

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0)
    for index in range(5):
        notifier.register(f"s{index}", _PRINCIPAL_A, _sender, visible=["one"])
    notifier.schedule_check()
    await notifier.flush()
    assert calls == 1
    assert sends == []


async def test_visibility_cache_invalidated_by_each_generation() -> None:
    """The cache never hides a change: every tick re-reads once per principal."""
    from app.proxy.list_changed import ListChangedNotifier

    state = ["one"]
    calls = 0

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal calls
        calls += 1
        return list(state)

    sends: list[int] = []

    async def _sender() -> None:
        sends.append(1)

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0)
    notifier.register("s1", _PRINCIPAL_A, _sender, visible=["one"])
    notifier.schedule_check()
    await notifier.flush()
    assert (calls, sends) == (1, [])

    state.append("two")
    notifier.schedule_check()
    await notifier.flush()
    assert (calls, sends) == (2, [1])


async def test_visibility_recompute_single_flight_per_principal() -> None:
    """Concurrent sessions of one agent join the in-flight recompute."""
    from app.proxy.list_changed import ListChangedNotifier

    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return ["one"]

    async def _sender() -> None:
        return None

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0)
    for index in range(3):
        notifier.register(f"s{index}", _PRINCIPAL_A, _sender, visible=["one"])
    notifier.schedule_check()
    await asyncio.wait_for(entered.wait(), timeout=2)
    await asyncio.sleep(0)
    assert calls == 1
    release.set()
    await notifier.flush()
    assert calls == 1


async def test_visibility_recompute_concurrency_is_bounded() -> None:
    """Distinct principals queue on the notifier's semaphore, never the pool."""
    from app.proxy.list_changed import ListChangedNotifier

    active = 0
    peak = 0
    calls = 0
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal active, peak, calls
        calls += 1
        active += 1
        peak = max(peak, active)
        if active == 2:
            entered.set()
        try:
            await release.wait()
            return ["one"]
        finally:
            active -= 1

    async def _sender() -> None:
        return None

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0, max_concurrent_checks=2)
    for index in range(10):
        principal = AgentPrincipal(agent_id=100 + index, agent_name="a", workspace_id=1)
        notifier.register(f"s{index}", principal, _sender, visible=["one"])
    notifier.schedule_check()
    await asyncio.wait_for(entered.wait(), timeout=2)
    assert peak == 2
    release.set()
    await notifier.flush()
    assert calls == 10
    assert peak == 2


async def test_visibility_provider_not_called_during_coalesce_sleep() -> None:
    """The DB-backed recompute never runs while a check is waiting."""
    from app.proxy.list_changed import ListChangedNotifier

    calls = 0
    sleeping = asyncio.Event()
    release = asyncio.Event()

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal calls
        calls += 1
        return ["one"]

    async def _sender() -> None:
        return None

    async def _sleep(_delay: float) -> None:
        sleeping.set()
        await release.wait()

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0.05, sleep=_sleep)
    notifier.register("s1", _PRINCIPAL_A, _sender, visible=["one"])
    notifier.schedule_check()
    await asyncio.wait_for(sleeping.wait(), timeout=2)
    assert calls == 0
    release.set()
    await notifier.flush()
    assert calls == 1


async def test_tick_during_coalesce_sleep_does_not_duplicate_check() -> None:
    """A tick inside the sleep is absorbed and fails to trigger a duplicate recompute."""
    from app.proxy.list_changed import ListChangedNotifier

    state = ["one"]
    calls = 0
    sleeping = asyncio.Event()
    release = asyncio.Event()

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal calls
        calls += 1
        return list(state)

    async def _sender() -> None:
        sends.append(1)

    async def _sleep(_delay: float) -> None:
        sleeping.set()
        await release.wait()

    sends: list[int] = []
    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0.05, sleep=_sleep)
    notifier.register("s1", _PRINCIPAL_A, _sender, visible=["one"])
    state.append("two")
    notifier.schedule_check()
    await asyncio.wait_for(sleeping.wait(), timeout=2)
    notifier.schedule_check()
    release.set()
    await notifier.flush()
    assert calls == 1
    assert sends == [1]


async def test_failed_visibility_recompute_releases_flight_for_next_tick(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from app.proxy.list_changed import ListChangedNotifier

    attempts = 0

    async def _provider(principal: AgentPrincipal) -> list[str]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("db unavailable")
        return ["one", "two"]

    sends: list[int] = []

    async def _sender() -> None:
        sends.append(1)

    notifier = ListChangedNotifier(_provider, coalesce_window_seconds=0)
    notifier.register("s1", _PRINCIPAL_A, _sender, visible=["one"])
    with caplog.at_level(logging.WARNING):
        notifier.schedule_check()
        await notifier.flush()
    assert (attempts, sends) == (1, [])
    notifier.schedule_check()
    await notifier.flush()
    assert (attempts, sends) == (2, [1])
