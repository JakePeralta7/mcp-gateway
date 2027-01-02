"""Resources serving (T30b): list/read/templates/subscribe + list_changed.

Fake seams only (fake manager/handles/downstream sessions, monkeypatched
grant resolution, captured audit rows). No live servers. Patterns mirror
test_tools_list.py / test_list_changed.py / test_primitives_substrate.py.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest
from mcp.shared.exceptions import MCPError
from mcp.shared.subscriptions import ResourcesListChanged, ResourceUpdated

from app.audit import schema as audit_schema
from app.mcps.connection import McpConnection
from app.mcps.manager import McpManager
from app.proxy import gatekeeper as gatekeeper_module
from app.proxy import gateway_server as gateway_server_module
from app.proxy.gateway_server import GatewayServer
from app.proxy.rbac import AgentPrincipal, Grant
from app.proxy.resource_subscriptions import ResourceSubscriptionRegistry
from app.proxy.settings import ProxySettings

LEGACY = "2025-11-25"
MODERN = "2026-07-28"

_PRINCIPAL_A = AgentPrincipal(agent_id=5, agent_name="a", workspace_id=1)
_PRINCIPAL_B = AgentPrincipal(agent_id=6, agent_name="b", workspace_id=1)
_NS = "gw.ws.alpha+file:///a.txt"
_ORIGINAL = "file:///a.txt"


def _resource(uri: str, name: str = "r") -> types.Resource:
    return types.Resource(name=name, uri=uri)


def _template(uri_template: str, name: str = "t") -> types.ResourceTemplate:
    return types.ResourceTemplate(name=name, uri_template=uri_template)


def _caps() -> types.ServerCapabilities:
    return types.ServerCapabilities(
        resources=types.ResourcesCapability(list_changed=True, subscribe=True)
    )


class _DownstreamSession:
    """Fake downstream ClientSession slice used by the fake manager."""

    def __init__(self) -> None:
        self.read_calls: list[str] = []
        self.read_result: Any = None
        self.read_exc: Exception | None = None
        self.subscribes: list[str] = []
        self.unsubscribes: list[str] = []

    async def read_resource(self, uri: str, **_kwargs: Any) -> Any:
        self.read_calls.append(uri)
        if self.read_exc is not None:
            raise self.read_exc
        return self.read_result

    async def subscribe_resource(self, uri: str, **_kwargs: Any) -> types.EmptyResult:
        self.subscribes.append(uri)
        return types.EmptyResult()

    async def unsubscribe_resource(self, uri: str, **_kwargs: Any) -> types.EmptyResult:
        self.unsubscribes.append(uri)
        return types.EmptyResult()


def _handle(
    mcp_id: int = 1,
    slug: str = "alpha",
    *,
    resources: list[types.Resource] | None = None,
    templates: list[types.ResourceTemplate] | None = None,
    session: Any = None,
    era: str = "legacy",
    ttl_ms: int | None = 5000,
    workspace_id: int = 1,
) -> SimpleNamespace:
    return SimpleNamespace(
        mcp=SimpleNamespace(id=mcp_id, workspace_id=workspace_id, name=slug),
        ws_slug="ws",
        slug=slug,
        tools=[],
        prompts=[],
        resources=list(resources or []),
        resource_templates=list(templates or []),
        server_capabilities=_caps(),
        resources_list_ttl_ms=ttl_ms,
        resources_list_cache_scope="private",
        resource_templates_list_ttl_ms=ttl_ms,
        resource_templates_list_cache_scope="private",
        connected=True,
        session=session if session is not None else _DownstreamSession(),
        era=era,
        status="connected",
    )


class _FakeManager:
    def __init__(self, handles: list[Any]) -> None:
        self.handles = list(handles)
        self.tools_hook: Any = None
        self.resources_hook: Any = None
        self.updated_hook: Any = None
        self.downstream_subscribes: list[tuple[int, str]] = []
        self.downstream_unsubscribes: list[tuple[int, str]] = []
        self.read_calls: list[tuple[int, str]] = []

    def connected_handles(self) -> list[Any]:
        return list(self.handles)

    def handle_by_namespace(self, ws_slug: str, mcp_slug_: str) -> Any:
        for handle in self.handles:
            if handle.ws_slug == ws_slug and handle.slug == mcp_slug_:
                return handle
        return None

    def handle(self, mcp_id: int) -> Any:
        for handle in self.handles:
            if handle.mcp.id == mcp_id:
                return handle
        return None

    def set_tools_changed_hook(self, hook: Any) -> None:
        self.tools_hook = hook

    def set_resources_changed_hook(self, hook: Any) -> None:
        self.resources_hook = hook

    def set_resource_updated_hook(self, hook: Any) -> None:
        self.updated_hook = hook

    def fire_resources_changed(self) -> None:
        assert self.resources_hook is not None
        self.resources_hook()

    def fire_resource_updated(self, handle: Any, uri: str) -> None:
        assert self.updated_hook is not None
        self.updated_hook(handle, uri)

    async def downstream_subscribe_resource(self, handle: Any, uri: str) -> None:
        self.downstream_subscribes.append((handle.mcp.id, uri))

    async def downstream_unsubscribe_resource(self, handle: Any, uri: str) -> None:
        self.downstream_unsubscribes.append((handle.mcp.id, uri))

    async def read_resource(self, handle: Any, uri: str) -> Any:
        self.read_calls.append((handle.mcp.id, uri))
        return await handle.session.read_resource(uri, allow_input_required=True)


class _FakeFactory:
    def __call__(self) -> Any:
        class _Ctx:
            async def __aenter__(self) -> Any:
                return SimpleNamespace()

            async def __aexit__(self, *exc: object) -> None:
                return None

        return _Ctx()


class _AgentSession:
    def __init__(self, session_id: str, *, fail_updated: bool = False) -> None:
        self._connection = SimpleNamespace(session_id=session_id)
        self.fail_updated = fail_updated
        self.updated: list[str] = []
        self.list_changed_sends = 0

    async def send_resource_updated(self, uri: str) -> None:
        if self.fail_updated:
            raise RuntimeError("session gone")
        self.updated.append(uri)

    async def send_resource_list_changed(self) -> None:
        self.list_changed_sends += 1


def _ctx(session: Any, *, version: str = LEGACY) -> Any:
    return SimpleNamespace(session=session, protocol_version=version)


def _grant(agent_id: int, mcp_ids: list[int]) -> Grant:
    return Grant(
        agent_id=agent_id,
        agent_name="agent",
        allowed=frozenset({(mid, "*") for mid in mcp_ids}),
    )


def _gateway(
    monkeypatch: pytest.MonkeyPatch,
    handles: list[Any],
    *,
    grants: dict[int, Grant],
    exposure: dict[int, str] | None = None,
    page_size: int = 100,
    window: float = 0.0,
    audit: list[dict[str, Any]] | None = None,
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
    if audit is not None:

        async def _record_audit(**kwargs: Any) -> None:
            audit.append(kwargs)

        monkeypatch.setattr(gateway_server_module, "record_audit", _record_audit)
    manager = _FakeManager(handles)
    server = GatewayServer(
        manager,  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        settings=ProxySettings(),
        cursor_key=b"test-cursor-key",
        resources_list_page_size=page_size,
        list_changed_coalesce_window_seconds=window,
    )
    return server, manager


@pytest.fixture
def principal() -> Iterator[None]:
    token = gateway_server_module.current_principal.set(_PRINCIPAL_A)
    yield
    gateway_server_module.current_principal.reset(token)


async def _with_principal(principal_: AgentPrincipal, coro: Any) -> Any:
    token = gateway_server_module.current_principal.set(principal_)
    try:
        return await coro
    finally:
        gateway_server_module.current_principal.reset(token)


async def _list(
    server: GatewayServer,
    principal_: AgentPrincipal,
    session: Any,
    *,
    version: str = LEGACY,
    cursor: str | None = None,
) -> Any:
    params = types.PaginatedRequestParams(cursor=cursor) if cursor is not None else None
    return await _with_principal(
        principal_, server._list_resources(_ctx(session, version=version), params)
    )


async def _list_templates(
    server: GatewayServer, principal_: AgentPrincipal, session: Any, *, cursor: str | None = None
) -> Any:
    params = types.PaginatedRequestParams(cursor=cursor) if cursor is not None else None
    return await _with_principal(principal_, server._list_resource_templates(_ctx(session), params))


async def _read(server: GatewayServer, principal_: AgentPrincipal, session: Any, uri: str) -> Any:
    return await _with_principal(
        principal_, server._read_resource(_ctx(session), types.ReadResourceRequestParams(uri=uri))
    )


async def _subscribe(
    server: GatewayServer, principal_: AgentPrincipal, session: Any, uri: str
) -> Any:
    return await _with_principal(
        principal_, server._subscribe_resource(_ctx(session), types.SubscribeRequestParams(uri=uri))
    )


async def _unsubscribe(
    server: GatewayServer, principal_: AgentPrincipal, session: Any, uri: str
) -> Any:
    return await _with_principal(
        principal_,
        server._unsubscribe_resource(_ctx(session), types.UnsubscribeRequestParams(uri=uri)),
    )


async def _settle(rounds: int = 6) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


# -- list serving ---------------------------------------------------------------


async def test_list_visible_namespaced_sorted_with_hints(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(
        resources=[_resource("file:///b.txt"), _resource(_ORIGINAL)],
        templates=[_template("file:///{id}")],
    )
    server, _manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    result = await _list(server, _PRINCIPAL_A, session)
    assert [r.uri for r in result.resources] == [_NS, "gw.ws.alpha+file:///b.txt"]
    assert result.ttl_ms == 5000
    assert result.cache_scope == "private"
    assert result.next_cursor is None
    templates = await _list_templates(server, _PRINCIPAL_A, session)
    assert [t.uri_template for t in templates.resource_templates] == ["gw.ws.alpha+file:///{id}"]


async def test_list_exact_grant_and_search_mode_see_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    exact = Grant(agent_id=5, agent_name="a", allowed=frozenset({(1, "echo")}))
    server, _m = _gateway(monkeypatch, [handle], grants={5: exact})
    result = await _list(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert result.resources == []

    search_server, _m2 = _gateway(
        monkeypatch,
        [handle],
        grants={5: _grant(5, [1])},
        exposure={5: "search"},
    )
    result2 = await _list(search_server, _PRINCIPAL_A, _AgentSession("s2"))
    assert result2.resources == []
    templates2 = await _list_templates(search_server, _PRINCIPAL_A, _AgentSession("s2"))
    assert templates2.resource_templates == []


async def test_list_paginated_walk_and_invalid_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(f"file:///{i}.txt") for i in range(3)])
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, page_size=2)
    session = _AgentSession("s1")
    page1 = await _list(server, _PRINCIPAL_A, session)
    assert len(page1.resources) == 2
    assert page1.next_cursor
    page2 = await _list(server, _PRINCIPAL_A, session, cursor=page1.next_cursor)
    assert len(page2.resources) == 1
    assert page2.next_cursor is None
    with pytest.raises(MCPError) as excinfo:
        await _list(server, _PRINCIPAL_A, session, cursor="bogus-cursor")
    assert excinfo.value.code == types.INVALID_PARAMS


async def test_templates_paginated_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(templates=[_template(f"file:///{i}/{{id}}") for i in range(3)])
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, page_size=2)
    session = _AgentSession("s1")
    page1 = await _list_templates(server, _PRINCIPAL_A, session)
    assert len(page1.resource_templates) == 2
    page2 = await _list_templates(server, _PRINCIPAL_A, session, cursor=page1.next_cursor)
    assert len(page2.resource_templates) == 1
    assert page2.next_cursor is None


# -- read serving -----------------------------------------------------------------


async def test_read_happy_path_rewrites_text_and_blob_and_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.read_result = types.ReadResourceResult(
        ttl_ms=1234,
        contents=[
            types.TextResourceContents(uri=_ORIGINAL, text="SECRET-BODY"),
            types.BlobResourceContents(uri=_ORIGINAL, blob="aGVsbG8=", mime_type="text/plain"),
        ],
    )
    handle = _handle(resources=[_resource(_ORIGINAL)], session=downstream)
    audit: list[dict[str, Any]] = []
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, audit=audit)
    result = await _read(server, _PRINCIPAL_A, _AgentSession("s1"), _NS)
    assert manager.read_calls == [(1, _ORIGINAL)]
    assert [str(c.uri) for c in result.contents] == [_NS, _NS]
    assert result.contents[0].text == "SECRET-BODY"  # type: ignore[attr-defined]
    assert result.ttl_ms == 1234
    assert result.cache_scope == "private"
    assert len(audit) == 1
    row = audit[0]
    assert row["operation"] == "resource_read"
    assert row["status"] == "ok"
    det = row["details"]
    assert det["arguments"] == {"uri": _NS}
    assert det["result_bytes"] > 0
    assert "SECRET-BODY" not in repr(row)
    assert "aGVsbG8" not in repr(det)


async def test_read_template_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    downstream = _DownstreamSession()
    downstream.read_result = types.ReadResourceResult(
        contents=[types.TextResourceContents(uri="file:///42", text="answer")]
    )
    handle = _handle(templates=[_template("file:///{id}")], session=downstream)
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    result = await _read(server, _PRINCIPAL_A, _AgentSession("s1"), "gw.ws.alpha+file:///42")
    assert manager.read_calls == [(1, "file:///42")]
    assert str(result.contents[0].uri) == "gw.ws.alpha+file:///42"


async def test_read_grant_revoked_between_list_and_read_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.read_result = types.ReadResourceResult(
        contents=[types.TextResourceContents(uri=_ORIGINAL, text="x")]
    )
    handle = _handle(resources=[_resource(_ORIGINAL)], session=downstream)
    grants = {5: _grant(5, [1])}
    audit: list[dict[str, Any]] = []
    server, manager = _gateway(monkeypatch, [handle], grants=grants, audit=audit)
    listed = await _list(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert [r.uri for r in listed.resources] == [_NS]
    grants[5] = Grant(agent_id=5, agent_name="a", allowed=frozenset())
    with pytest.raises(MCPError) as excinfo:
        await _read(server, _PRINCIPAL_A, _AgentSession("s1"), _NS)
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "resource not found"
    assert excinfo.value.data == {"uri": _NS}
    assert manager.read_calls == []
    denied = [r for r in audit if r["operation"] == "resource_read_denied"]
    assert denied and denied[0]["reason"] == "not_visible"


async def test_read_coded_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    foreign = _handle(2, "beta", resources=[_resource(_ORIGINAL)], workspace_id=2)
    foreign.ws_slug = "ws2"
    server, _m = _gateway(monkeypatch, [handle, foreign], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    cases = [
        ("gw.ws.ghost+file:///x", "invalid resource uri"),
        ("gw.ws2.beta+file:///a.txt", "invalid resource uri"),
        ("file:///a.txt", "invalid resource uri"),
        ("gw.ws.alpha+noscheme", "invalid resource uri"),
        ("gw.ws.alpha+file:///missing.txt", "resource not found"),
    ]
    for uri, message in cases:
        with pytest.raises(MCPError) as excinfo:
            await _read(server, _PRINCIPAL_A, session, uri)
        assert excinfo.value.code == types.INVALID_PARAMS, uri
        assert excinfo.value.message == message, uri
        assert excinfo.value.data == {"uri": uri}, uri


async def test_read_downstream_not_found_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    downstream = _DownstreamSession()
    downstream.read_exc = MCPError(
        code=types.INVALID_PARAMS, message="not found", data={"uri": _ORIGINAL}
    )
    handle = _handle(resources=[_resource(_ORIGINAL)], session=downstream)
    audit: list[dict[str, Any]] = []
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, audit=audit)
    with pytest.raises(MCPError) as excinfo:
        await _read(server, _PRINCIPAL_A, _AgentSession("s1"), _NS)
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.data == {"uri": _NS}
    assert audit[0]["operation"] == "resource_read_unavailable"
    assert audit[0]["reason"] == "downstream_not_found"


async def test_read_downstream_error_and_input_required(monkeypatch: pytest.MonkeyPatch) -> None:
    downstream = _DownstreamSession()
    handle = _handle(resources=[_resource(_ORIGINAL)], session=downstream)
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    downstream.read_exc = MCPError(code=types.INTERNAL_ERROR, message="boom")
    with pytest.raises(MCPError) as excinfo:
        await _read(server, _PRINCIPAL_A, session, _NS)
    assert excinfo.value.code == types.INTERNAL_ERROR
    downstream.read_exc = None
    downstream.read_result = types.InputRequiredResult(request_state="state")
    with pytest.raises(MCPError) as excinfo2:
        await _read(server, _PRINCIPAL_A, session, _NS)
    assert excinfo2.value.code == types.INTERNAL_ERROR
    assert "input required" in excinfo2.value.message


async def test_read_search_mode_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(
        monkeypatch, [handle], grants={5: _grant(5, [1])}, exposure={5: "search"}
    )
    with pytest.raises(MCPError) as excinfo:
        await _read(server, _PRINCIPAL_A, _AgentSession("s1"), _NS)
    assert excinfo.value.message == "resource not found"
    assert manager.read_calls == []


# -- subscribe lifecycle ------------------------------------------------------------


async def test_subscribe_refcount_two_sessions_one_downstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1]), 6: _grant(6, [1])})
    s1, s2 = _AgentSession("s1"), _AgentSession("s2")
    await _subscribe(server, _PRINCIPAL_A, s1, _NS)
    await _subscribe(server, _PRINCIPAL_B, s2, _NS)
    assert manager.downstream_subscribes == [(1, _ORIGINAL)]
    assert server._resource_subscriptions.downstream_refcount(1, _ORIGINAL) == 2
    await _subscribe(server, _PRINCIPAL_A, s1, _NS)
    assert manager.downstream_subscribes == [(1, _ORIGINAL)]
    await _unsubscribe(server, _PRINCIPAL_A, s1, _NS)
    assert manager.downstream_unsubscribes == []
    await _unsubscribe(server, _PRINCIPAL_B, s2, _NS)
    assert manager.downstream_unsubscribes == [(1, _ORIGINAL)]
    assert server._resource_subscriptions.downstream_refcount(1, _ORIGINAL) == 0


async def test_updated_fanout_only_to_subscribers(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    subscribed, bystander = _AgentSession("s1"), _AgentSession("s2")
    await _subscribe(server, _PRINCIPAL_A, subscribed, _NS)
    manager.fire_resource_updated(handle, _ORIGINAL)
    await _settle()
    assert subscribed.updated == [_NS]
    assert bystander.updated == []


async def test_updated_after_revocation_dropped_and_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    grants = {5: _grant(5, [1])}
    server, manager = _gateway(monkeypatch, [handle], grants=grants)
    session = _AgentSession("s1")
    await _subscribe(server, _PRINCIPAL_A, session, _NS)
    grants[5] = Grant(agent_id=5, agent_name="a", allowed=frozenset())
    manager.fire_resource_updated(handle, _ORIGINAL)
    await _settle()
    assert session.updated == []
    assert manager.downstream_unsubscribes == [(1, _ORIGINAL)]
    assert server._resource_subscriptions.subscription_count(_NS) == 0


async def test_dead_session_send_failure_drops_and_releases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    dead = _AgentSession("dead", fail_updated=True)
    live = _AgentSession("live")
    await _subscribe(server, _PRINCIPAL_A, dead, _NS)
    await _subscribe(server, _PRINCIPAL_A, live, _NS)
    manager.fire_resource_updated(handle, _ORIGINAL)
    await _settle()
    assert live.updated == [_NS]
    assert server._resource_subscriptions.subscription_count(_NS) == 1
    assert manager.downstream_unsubscribes == []


async def test_dead_session_ttl_sweep_releases_downstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """TTL sweep releases downstream refcounts for dead sessions; fails if subscriptions leak."""
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    clock = [100.0]
    server._resource_subscriptions = ResourceSubscriptionRegistry(
        entry_ttl_seconds=0.05, clock=lambda: clock[0]
    )
    session = _AgentSession("s1")
    await _subscribe(server, _PRINCIPAL_A, session, _NS)
    assert manager.downstream_subscribes == [(1, _ORIGINAL)]
    clock[0] += 0.07
    await server._sweep_resource_subscriptions()
    assert manager.downstream_unsubscribes == [(1, _ORIGINAL)]
    assert server._resource_subscriptions.session_count == 0


async def test_subscribe_denied_and_unsubscribe_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    exact = Grant(agent_id=5, agent_name="a", allowed=frozenset({(1, "echo")}))
    server, manager = _gateway(monkeypatch, [handle], grants={5: exact})
    session = _AgentSession("s1")
    with pytest.raises(MCPError) as excinfo:
        await _subscribe(server, _PRINCIPAL_A, session, _NS)
    assert excinfo.value.message == "resource not found"
    with pytest.raises(MCPError) as excinfo2:
        await _subscribe(server, _PRINCIPAL_A, session, "file:///a.txt")
    assert excinfo2.value.message == "invalid resource uri"
    assert manager.downstream_subscribes == []
    result = await _unsubscribe(server, _PRINCIPAL_A, session, _NS)
    assert isinstance(result, types.EmptyResult)
    assert manager.downstream_unsubscribes == []


# -- resources/list_changed ----------------------------------------------------------


async def test_resources_list_changed_only_affected_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1]), 6: _grant(6, [])})
    a_session, b_session = _AgentSession("sa"), _AgentSession("sb")
    await _list(server, _PRINCIPAL_A, a_session)
    await _list(server, _PRINCIPAL_B, b_session)
    handle.resources.append(_resource("file:///new.txt"))
    manager.fire_resources_changed()
    await server.flush_list_changed_notifications()
    assert a_session.list_changed_sends == 1
    assert b_session.list_changed_sends == 0
    manager.fire_resources_changed()
    await server.flush_list_changed_notifications()
    assert a_session.list_changed_sends == 1


async def test_resources_list_changed_coalesces_burst(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    await _list(server, _PRINCIPAL_A, session)
    handle.resources.append(_resource("file:///n1.txt"))
    manager.fire_resources_changed()
    handle.resources.append(_resource("file:///n2.txt"))
    manager.fire_resources_changed()
    await server.flush_list_changed_notifications()
    assert session.list_changed_sends == 1


async def test_resources_list_changed_modern_bus_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    events: list[Any] = []
    token = gateway_server_module.current_principal.set(_PRINCIPAL_A)
    try:
        server._list_changed_bus.subscribe(events.append)
    finally:
        gateway_server_module.current_principal.reset(token)
    await _list(server, _PRINCIPAL_A, _AgentSession("sm"), version=MODERN)
    handle.resources.append(_resource("file:///new.txt"))
    manager.fire_resources_changed()
    await server.flush_list_changed_notifications()
    assert [type(e) for e in events] == [ResourcesListChanged]


# -- capability honesty ---------------------------------------------------------------


def test_capability_honesty_per_era(monkeypatch: pytest.MonkeyPatch) -> None:
    server, _m = _gateway(monkeypatch, [], grants={5: _grant(5, [])})
    modern_caps = server.server.get_capabilities(protocol_version=MODERN)
    assert modern_caps.resources is not None
    assert modern_caps.resources.list_changed is True
    assert modern_caps.resources.subscribe is False
    legacy_caps = server.server.create_initialization_options().capabilities
    assert legacy_caps.resources is not None
    assert legacy_caps.resources.list_changed is True
    assert legacy_caps.resources.subscribe is True
    # Prompts are served since T31 (detailed honesty asserts live in
    # test_prompts_serving.py); resources assertions above are unchanged.
    assert modern_caps.prompts is not None
    assert modern_caps.prompts.list_changed is True
    assert legacy_caps.prompts is not None
    assert legacy_caps.prompts.list_changed is True
    from mcp_types.methods import validate_client_request

    with pytest.raises(KeyError):
        validate_client_request("resources/subscribe", MODERN, {})
    validate_client_request("resources/subscribe", LEGACY, {"uri": _NS})


# -- downstream manager seams ------------------------------------------------------------


class _Runtime:
    async def remove(self, name: str) -> None:
        return None

    async def remove_volume(self, name: str) -> None:
        return None


class _FakeSubscription:
    def __init__(self, queue: asyncio.Queue[Any]) -> None:
        self._queue = queue

    def __aiter__(self) -> _FakeSubscription:
        return self

    async def __anext__(self) -> Any:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


async def test_modern_downstream_listen_driver_events_and_refilter() -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    manager._subscriptions.reconnect_delay_seconds = 0.0
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    queue: asyncio.Queue[Any] = asyncio.Queue()

    @asynccontextmanager
    async def _fake_listen(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any,
    ) -> Any:
        filters.append(
            (resources_list_changed, prompts_list_changed, tuple(resource_subscriptions))
        )
        yield _FakeSubscription(queue)

    manager._subscriptions.listen_factory = _fake_listen  # type: ignore[assignment]
    refreshed: list[int] = []
    manager._subscriptions.schedule_primitives_refresh = (  # type: ignore[method-assign]
        lambda handle: refreshed.append(handle.mcp.id)
    )
    updated: list[tuple[Any, str]] = []
    manager.set_resource_updated_hook(lambda handle, uri: updated.append((handle, uri)))
    handle = _handle(session=object(), era="modern", resources=[_resource(_ORIGINAL)])
    handle.connected = True

    await manager.downstream_subscribe_resource(handle, _ORIGINAL)
    await _settle()
    assert filters == [(True, False, (_ORIGINAL,))]
    await queue.put(ResourceUpdated(uri=_ORIGINAL))
    await queue.put(ResourceUpdated(uri="file:///unwatched"))
    await queue.put(ResourcesListChanged())
    await _settle()
    assert updated == [(handle, _ORIGINAL)]
    assert refreshed == [1]
    await manager.downstream_unsubscribe_resource(handle, _ORIGINAL)
    await _settle()
    assert filters[-1] == (True, False, ())
    manager._subscriptions.stop_listen(handle)
    await _settle()


async def test_legacy_manager_subscribe_and_reconnect_restore() -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    downstream = _DownstreamSession()
    handle = _handle(session=downstream, era="legacy", resources=[_resource(_ORIGINAL)])
    await manager.downstream_subscribe_resource(handle, _ORIGINAL)
    assert downstream.subscribes == [_ORIGINAL]
    await manager.downstream_unsubscribe_resource(handle, _ORIGINAL)
    assert downstream.unsubscribes == [_ORIGINAL]
    await manager.downstream_subscribe_resource(handle, _ORIGINAL)
    downstream.subscribes.clear()
    await manager._subscriptions.restore(handle)
    assert downstream.subscribes == [_ORIGINAL]


async def test_connection_tee_dispatches_resource_updated() -> None:
    class _Conn(McpConnection):
        async def _open_transport(self, *args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError

    conn = object.__new__(_Conn)
    fired: list[str] = []
    conn.resource_updated_handler = fired.append  # type: ignore[attr-defined]
    conn.tools_list_changed_handler = None  # type: ignore[attr-defined]
    conn.resources_list_changed_handler = None  # type: ignore[attr-defined]
    conn.prompts_list_changed_handler = None  # type: ignore[attr-defined]
    await conn._downstream_message_handler(
        types.ResourceUpdatedNotification(
            params=types.ResourceUpdatedNotificationParams(uri=_ORIGINAL)
        )
    )
    assert fired == [_ORIGINAL]


# -- audit schema + owner hint ------------------------------------------------------------


def test_audit_schema_registers_resource_read_ops() -> None:
    spec = audit_schema.spec_for("resource_read")
    assert spec.dataset == "resource_activity"
    assert spec.object_type == "resource"
    summary = audit_schema.summary_for(spec)
    assert summary.subject == "resource"
    row = audit_schema.normalize_event(
        operation="resource_read",
        status="ok",
        reason=None,
        details={"mcp_id": 1, "mcp_name": "alpha", "uri": _NS, "arguments": {"uri": _NS}},
        workspace_id=1,
        actor_type="agent",
        actor_id="5",
    )
    assert row["object_name"] == _NS


async def test_owner_hint_parses_namespaced_resource_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import app_factory

    seen: dict[str, Any] = {}

    async def _fake_mcp_id(
        factory: Any, ws_slug: str, mcp_slug_: str, *, workspace_id: Any = None
    ) -> int:
        seen["ns"] = (ws_slug, mcp_slug_, workspace_id)
        return 999

    async def _fake_non_owner(
        factory: Any, workspace_id: int, owner: str, *, mcp_id: Any = None
    ) -> str | None:
        seen["mcp_id"] = mcp_id
        return "replica-b" if mcp_id == 999 else None

    monkeypatch.setattr(app_factory, "mcp_id_for_namespace", _fake_mcp_id)
    monkeypatch.setattr(app_factory, "non_owner_hint", _fake_non_owner)
    fake_manager = SimpleNamespace(handle_by_namespace=lambda *_a: None)
    hint = app_factory.make_owner_hint(fake_manager, object())  # type: ignore[arg-type]
    assert await hint(1, _NS) == "replica-b"
    assert seen["ns"] == ("ws", "alpha", 1)
    assert seen["mcp_id"] == 999


async def test_json_owner_name_extracts_resource_uri() -> None:
    from app.proxy.http_transport import _json_tool_name

    body = json.dumps({"method": "resources/read", "params": {"uri": _NS}}).encode()

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    name, _replay = await _json_tool_name(_receive)
    assert name == _NS


# -- fix round 1: cross-owner template authorization (Critical) -------------------


async def test_cross_owner_template_does_not_authorize(monkeypatch: pytest.MonkeyPatch) -> None:
    alpha_down = _DownstreamSession()
    beta_down = _DownstreamSession()
    beta_down.read_result = types.ReadResourceResult(
        contents=[types.TextResourceContents(uri="file:///7", text="beta-body")]
    )
    alpha = _handle(1, "alpha", templates=[_template("file:///{id}")], session=alpha_down)
    beta = _handle(2, "beta", templates=[_template("file:///{id}")], session=beta_down)
    grants = {5: _grant(5, [2])}  # wildcard on beta ONLY
    server, manager = _gateway(monkeypatch, [alpha, beta], grants=grants)
    session = _AgentSession("s1")
    alpha_uri = "gw.ws.alpha+file:///42"

    # Read: beta's same-shaped template must not authorize alpha's URI.
    with pytest.raises(MCPError) as excinfo:
        await _read(server, _PRINCIPAL_A, session, alpha_uri)
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "resource not found"
    assert manager.read_calls == []
    assert alpha_down.read_calls == []

    # Subscribe: same leak path, same denial; downstream never called.
    with pytest.raises(MCPError) as excinfo2:
        await _subscribe(server, _PRINCIPAL_A, session, alpha_uri)
    assert excinfo2.value.message == "resource not found"
    assert manager.downstream_subscribes == []

    # Same-owner template still works for the granted owner.
    beta_result = await _read(server, _PRINCIPAL_A, session, "gw.ws.beta+file:///7")
    assert str(beta_result.contents[0].uri) == "gw.ws.beta+file:///7"
    assert manager.read_calls == [(2, "file:///7")]

    # Fan-out: subscribe while alpha is granted, revoke alpha (beta keeps
    # its same-shaped template), then an alpha update must not fan out.
    grants[5] = _grant(5, [1, 2])
    fan_session = _AgentSession("fan")
    await _subscribe(server, _PRINCIPAL_A, fan_session, alpha_uri)
    assert manager.downstream_subscribes == [(1, "file:///42")]
    grants[5] = _grant(5, [2])
    manager.fire_resource_updated(alpha, "file:///42")
    await _settle()
    assert fan_session.updated == []
    assert manager.downstream_unsubscribes == [(1, "file:///42")]
    assert server._resource_subscriptions.subscription_count(alpha_uri) == 0


# -- fix round 1: desired-set rollback on subscribe failure (Important 1) ---------


async def test_manager_subscribe_failure_rolls_back_desired_set() -> None:
    class _FlakySession(_DownstreamSession):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False
            self.attempts: list[str] = []

        async def subscribe_resource(self, uri: str, **kwargs: Any) -> types.EmptyResult:
            self.attempts.append(uri)
            if self.fail:
                raise RuntimeError("downstream refused")
            return await super().subscribe_resource(uri, **kwargs)

    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    downstream = _FlakySession()
    downstream.fail = True
    handle = _handle(session=downstream, era="legacy", resources=[_resource(_ORIGINAL)])
    with pytest.raises(RuntimeError):
        await manager.downstream_subscribe_resource(handle, _ORIGINAL)
    assert not manager._subscriptions.desired(1)
    # Reconnect restore replays nothing after the failed subscribe.
    downstream.fail = False
    await manager._subscriptions.restore(handle)
    assert downstream.subscribes == []
    # Retry: exactly one successful downstream subscribe call.
    await manager.downstream_subscribe_resource(handle, _ORIGINAL)
    assert downstream.subscribes == [_ORIGINAL]
    assert downstream.attempts == [_ORIGINAL, _ORIGINAL]


async def test_gateway_subscribe_downstream_failure_maps_32603(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(resources=[_resource(_ORIGINAL)])
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})

    async def _boom(handle_: Any, uri: str) -> None:
        raise RuntimeError("downstream subscribe exploded")

    manager.downstream_subscribe_resource = _boom  # type: ignore[method-assign]
    with pytest.raises(MCPError) as excinfo:
        await _subscribe(server, _PRINCIPAL_A, _AgentSession("s1"), _NS)
    assert excinfo.value.code == types.INTERNAL_ERROR
    assert server._resource_subscriptions.downstream_refcount(1, _ORIGINAL) == 0
    assert server._resource_subscriptions.subscription_count(_NS) == 0


# -- fix round 1: listen restart sequencing + _run exit join (Important 2) --------


async def test_listen_restart_awaits_old_task_exit() -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    manager._subscriptions.reconnect_delay_seconds = 0.0
    queue: asyncio.Queue[Any] = asyncio.Queue()
    entered: list[tuple[tuple[str, ...], bool | None]] = []
    holder: dict[str, Any] = {}

    @asynccontextmanager
    async def _fake_listen(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any,
    ) -> Any:
        previous = holder.get("task")
        entered.append(
            (tuple(resource_subscriptions), previous.done() if previous is not None else None)
        )
        yield _FakeSubscription(queue)

    manager._subscriptions.listen_factory = _fake_listen  # type: ignore[assignment]
    handle = _handle(session=object(), era="modern", resources=[_resource(_ORIGINAL)])
    handle.connected = True
    await manager.downstream_subscribe_resource(handle, "file:///a.txt")
    await _settle()
    first_task = manager._subscriptions.listen_task(1)
    assert first_task is not None
    holder["task"] = first_task
    await manager.downstream_subscribe_resource(handle, "file:///b.txt")
    await _settle()
    assert first_task.done()
    assert entered == [
        (("file:///a.txt",), None),
        (("file:///a.txt", "file:///b.txt"), True),
    ]
    await manager._subscriptions.stop_and_join_listen(handle)
    assert manager._subscriptions.listen_task(1) is None


async def test_run_exception_after_driver_start_joins_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.mcps.handle import McpHandle
    from app.mcps.primitives import PrimitivesCapture

    class _PreflightRuntime(_Runtime):
        async def preflight(self, cfg: Any) -> None:
            return None

    manager = McpManager(runtime=_PreflightRuntime())  # type: ignore[arg-type]
    manager._subscriptions.reconnect_delay_seconds = 0.0
    queue: asyncio.Queue[Any] = asyncio.Queue()

    @asynccontextmanager
    async def _fake_listen(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any,
    ) -> Any:
        yield _FakeSubscription(queue)

    manager._subscriptions.listen_factory = _fake_listen  # type: ignore[assignment]
    handle = McpHandle(
        mcp=SimpleNamespace(id=1, workspace_id=1, name="alpha", transport="stdio"),  # type: ignore[arg-type]
        slug="alpha",
        ws_slug="ws",
        container_name="mcp-gw-ws-alpha",
        volume_name="vol",
    )
    primitives = PrimitivesCapture(server_capabilities=_caps(), resources=[_resource(_ORIGINAL)])
    result = SimpleNamespace(
        session=object(),
        era="modern",
        protocol_version=MODERN,
        tools=[],
        list_ttl_ms=None,
        list_cache_scope=None,
        primitives=primitives,
        diagnostic=SimpleNamespace(code=None, message=None),
    )

    class _FakeConn:
        @asynccontextmanager
        async def connect(self) -> Any:
            yield result

    holder: dict[str, Any] = {}

    async def _record_event(**kwargs: Any) -> None:
        if "task" not in holder:
            holder["task"] = manager._subscriptions.listen_task(1)
            assert holder["task"] is not None
            holder["generation"] = manager._subscriptions.listen_generation(1)
            # Yield once so the driver task takes its first step before the
            # failure (the real _record_event awaits the DB here); without
            # it the task is cancelled before ever starting.
            await asyncio.sleep(0)
            raise RuntimeError("record boom")

    async def _fail_attempt(handle_: Any, diagnostic: Any, operation: str, started_at: Any) -> None:
        handle_.status = "failed"

    async def _finalize_tools(handle_: Any, tools: Any, annotations: Any) -> None:
        return None

    manager._launch_config = lambda m, ws, vol: SimpleNamespace(  # type: ignore[method-assign]
        image_ref=lambda: "img:1"
    )
    manager._create_connection = lambda *a, **k: _FakeConn()  # type: ignore[method-assign]
    manager._catalog_entry = lambda m: None  # type: ignore[method-assign]
    manager._connection_runner.finalize_tools = _finalize_tools  # type: ignore[method-assign]
    manager._lifecycle._fail_attempt = _fail_attempt  # type: ignore[method-assign]
    manager._record_event = _record_event  # type: ignore[method-assign]
    monkeypatch.setattr(
        "app.mcps.lifecycle.preflight_container",
        lambda cfg: SimpleNamespace(ok=True),
    )

    await manager._lifecycle.run_connection(handle)
    assert holder["task"].done()
    assert manager._subscriptions.listen_task(1) is None
    assert manager._subscriptions.listen_generation(1) > holder["generation"]
    assert handle.status == "failed"
