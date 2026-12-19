"""FastMCP/mcp private-API contract tests (T27b) -- the SDK-bump alarm.

Each test pins one private-API reliance the gateway carries (enumerated in
the pyproject.toml dependency comment) by exercising the *observable
behaviour* it depends on against the real installed SDK, and names the
private API it pins in its docstring. If a future fastmcp/mcp bump changes
the shape of any of these, the corresponding test fails loudly and
specifically instead of the gateway breaking at runtime in production.
Surface-only checks that predate this file live in test_tool_search.py;
these tests are behavioural on top of them.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest
from mcp.client.session import ClientSession
from mcp.server.connection import Connection
from mcp.server.session import ServerSession
from starlette.testclient import TestClient


def _sessionful_app() -> Any:
    """An app built exactly like ``app_factory.build_mcp_starlette_app``.

    FastMCP + ``_mcp_server`` swap + ``http_app`` with the gateway's kwargs
    (sessionful, T27b). Each call is a fresh "replica": its own SDK
    session manager with its own in-memory sessions.
    """
    from fastmcp import FastMCP
    from mcp.server.lowlevel.server import Server

    async def _list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name="contract_tool",
                    description="served by the swapped server",
                    input_schema={"type": "object"},
                )
            ]
        )

    fastmcp_server = FastMCP("contract-test")
    fastmcp_server._mcp_server = Server(  # type: ignore[assignment]
        "contract", version="0.1.0", on_list_tools=_list_tools
    )
    return fastmcp_server.http_app(
        path="/{agent_guid}",
        transport="streamable-http",
        stateless_http=False,
    )


def _sse_messages(text: str) -> list[dict[str, Any]]:
    return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]


def _initialize(client: TestClient, headers: dict[str, str]) -> Any:
    return client.post(
        "/agent-1",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "contract", "version": "0"},
            },
        },
        headers=headers,
    )


# -- FastMCP._mcp_server swap (app_factory.build_mcp_starlette_app) ---------


def test_mcp_server_swap_actually_serves_gateway_handlers() -> None:
    """Pins ``FastMCP._mcp_server`` assignment (private attribute swap).

    Mirrors ``app_factory.build_mcp_starlette_app`` exactly: build a
    FastMCP, swap its ``_mcp_server`` for a low-level gateway-style server,
    wrap with ``http_app`` and drive a real initialize/tools/list exchange
    over ASGI. If a bump removes/renames ``_mcp_server`` or stops honouring
    the swap, requests stop reaching the swapped server's handlers and this
    fails here instead of in production.
    """
    from fastmcp import FastMCP
    from mcp.server.lowlevel.server import Server

    async def _list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name="contract_tool",
                    description="served by the swapped server",
                    input_schema={"type": "object"},
                )
            ]
        )

    low_level = Server("contract", version="0.1.0", on_list_tools=_list_tools)
    fastmcp_server = FastMCP("contract-test")
    fastmcp_server._mcp_server = low_level  # type: ignore[assignment]

    app = fastmcp_server.http_app(
        path="/{agent_guid}",
        transport="streamable-http",
        stateless_http=False,
    )

    def _sse_messages(text: str) -> list[dict[str, Any]]:
        return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]

    accept = {"Accept": "application/json, text/event-stream"}
    with TestClient(app) as client:
        init = client.post(
            "/agent-1",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "contract", "version": "0"},
                },
            },
            headers=accept,
        )
        assert init.status_code == 200
        session_id = init.headers.get("mcp-session-id")
        assert session_id, "sessionful http_app must assign a session id"
        headers = {**accept, "mcp-session-id": session_id}
        initialized = client.post(
            "/agent-1",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=headers,
        )
        assert initialized.status_code == 202
        listed = client.post(
            "/agent-1",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=headers,
        )
        assert listed.status_code == 200
        messages = _sse_messages(listed.text)
        assert len(messages) == 1
        tools = messages[0]["result"]["tools"]
        assert [t["name"] for t in tools] == ["contract_tool"]


def test_http_app_accepts_gateway_kwargs() -> None:
    """Pins ``FastMCP.http_app(path=, transport=, stateless_http=)`` kwargs.

    ``app_factory`` calls ``http_app`` with exactly these kwargs; actually
    calling it (not just inspecting the signature, as test_tool_search.py
    does) proves the kwargs are accepted *and* produce the mounted route.
    ``stateless_http=False`` is load-bearing (T27b): it is the only mode
    where standalone/listen streams can carry list_changed to a client.
    """
    from fastmcp import FastMCP

    app = FastMCP("contract-test").http_app(
        path="/{agent_guid}",
        transport="streamable-http",
        stateless_http=False,
    )
    assert any(getattr(route, "path", None) == "/{agent_guid}" for route in app.routes)


# -- search-transform private _search (proxy/tool_search.py) ----------------


async def test_search_transform_private_search_method() -> None:
    """Pins ``BM25SearchTransform._search`` / ``RegexSearchTransform._search``.

    ``ToolSearcher.search`` awaits ``self._transform._search(fast, query)``
    and maps results back by name. This calls the private method directly
    on both transforms with FastMCP tools and asserts the matching tool is
    yielded -- a bump that renames the method, changes its coroutine
    nature, or changes its ranking contract fails here specifically.
    """
    from fastmcp.server.transforms.search import BM25SearchTransform, RegexSearchTransform
    from fastmcp.tools.base import Tool as FastMCPTool

    tools = [
        FastMCPTool(
            name="fetch_url", description="Fetch a URL from the web", parameters={"type": "object"}
        ),
        FastMCPTool(
            name="send_email", description="Send an email message", parameters={"type": "object"}
        ),
    ]
    for transform in (BM25SearchTransform(), RegexSearchTransform()):
        assert inspect.iscoroutinefunction(transform._search)
        matched = await transform._search(tools, "fetch")
        assert "fetch_url" in [m.name for m in matched]


# -- _to_fastmcp whitelist carriage (proxy/tool_search.py) ------------------


def test_to_fastmcp_whitelist_preserves_fields_t27a_relies_on() -> None:
    """Pins ``FastMCPTool(...)`` kwargs + ``to_mcp_tool`` field carriage.

    The gateway's ``_to_fastmcp`` whitelist (name/title/description/
    parameters/output_schema/annotations/icons/execution/meta) only works
    if FastMCP's ``Tool`` accepts those constructor fields and its
    serializer emits them back -- including the ``_meta`` gatewayCacheHints
    seam T27a built. Asserted through both ``to_mcp_tool()`` and the search
    output serializer the gateway actually renders with.
    """
    from fastmcp.server.transforms.search import serialize_tools_for_output_json

    from mcp_gateway.proxy.tool_search import _to_fastmcp
    from mcp_gateway.proxy.tools_list import CACHE_HINTS_META_KEY, with_cache_hints

    tool = types.Tool(
        name="ws__alpha__fetch",
        title="Fetch",
        description="Fetch a URL",
        input_schema={"type": "object", "properties": {"url": {"type": "string"}}},
        output_schema={"type": "object"},
        annotations=types.ToolAnnotations(readOnlyHint=True),
        icons=[types.Icon(src="https://example.invalid/icon.png")],
        execution=types.ToolExecution(taskSupport="forbidden"),
        meta={"vendor": "kept"},
    )
    tool = with_cache_hints(tool, ttl_ms=5000, cache_scope="private")

    fast = _to_fastmcp(tool)
    wire = fast.to_mcp_tool().model_dump(by_alias=True, mode="json", exclude_none=True)
    assert wire["name"] == "ws__alpha__fetch"
    assert wire["title"] == "Fetch"
    assert wire["inputSchema"]["properties"]["url"] == {"type": "string"}
    assert wire["outputSchema"] == {"type": "object"}
    assert wire["annotations"]["readOnlyHint"] is True
    assert wire["icons"][0]["src"] == "https://example.invalid/icon.png"
    assert wire["execution"]["taskSupport"] == "forbidden"
    assert wire["_meta"]["vendor"] == "kept"
    assert wire["_meta"][CACHE_HINTS_META_KEY] == {"ttlMs": 5000, "cacheScope": "private"}

    payload = serialize_tools_for_output_json([fast])
    assert payload[0]["name"] == "ws__alpha__fetch"
    assert payload[0]["inputSchema"]["properties"]["url"] == {"type": "string"}
    assert payload[0]["outputSchema"] == {"type": "object"}


# -- ServerSession surface (proxy/list_changed.py, proxy/gateway_server.py) -


async def test_server_session_send_tool_list_changed_surface() -> None:
    """Pins ``ServerSession.send_tool_list_changed`` + ``ctx.session._connection``.

    The gateway's per-session registry keys sessions by
    ``session._connection.session_id`` (the per-request ``ServerSession``
    proxies all wrap one ``Connection``) and sends legacy notifications via
    the typed ``send_tool_list_changed()`` helper, which must route to the
    connection's standalone outbound (never the request-scoped channel).
    Exercised against the real ``ServerSession`` with a recording outbound.
    """
    captured: list[tuple[str, Any]] = []

    class _Outbound:
        async def notify(self, method: str, params: Any, opts: Any = None) -> None:
            captured.append((method, params))

        async def send_raw_request(self, method: str, params: Any, opts: Any = None) -> Any:
            raise AssertionError("standalone channel must not send requests")

    class _Connection:
        protocol_version = "2025-11-25"
        outbound = _Outbound()
        session_id = "contract-session"
        client_params = None
        client_capabilities = None

    class _RequestOutbound:
        can_send_request = False

        async def notify(self, method: str, params: Any, opts: Any = None) -> None:
            raise AssertionError("list_changed must not ride the request channel")

        async def send_raw_request(self, method: str, params: Any, opts: Any = None) -> Any:
            raise AssertionError("list_changed must not ride the request channel")

    # The Connection type itself must keep a session_id slot for the key.
    assert "session_id" in inspect.signature(Connection.__init__).parameters

    session = ServerSession(_RequestOutbound(), _Connection())  # type: ignore[arg-type]
    assert session._connection.session_id == "contract-session"  # noqa: SLF001 - the pinned private
    await session.send_tool_list_changed()
    assert captured == [("notifications/tools/list_changed", None)]
    notification = types.ToolListChangedNotification()
    assert notification.method == "notifications/tools/list_changed"


def test_gateway_capabilities_declare_tools_list_changed() -> None:
    """Pins ``Server.create_initialization_options`` + listen registration.

    ``_GatewayLowlevelServer`` forces ``NotificationOptions(tools_changed=
    True)`` for the legacy capability, and registering
    ``on_subscriptions_listen`` flips the modern (2026-07-28) capability.
    If a bump changes either derivation, clients would be told list_changed
    is unsupported while the gateway emits it (or vice versa) -- pin both.
    """
    from mcp_gateway.proxy import gatekeeper as gatekeeper_module
    from mcp_gateway.proxy.gateway_server import GatewayServer
    from mcp_gateway.proxy.rbac import Grant
    from mcp_gateway.proxy.settings import ProxySettings

    class _Manager:
        def connected_handles(self) -> list[Any]:
            return []

    class _Ctx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *exc: object) -> None:
            return None

    async def _fake_agent(db: Any, agent_id: int) -> Any:
        return SimpleNamespace(id=agent_id, policies=[], tool_exposure_mode=None)

    async def _fake_grant(db: Any, agent_row: Any, reader: Any = None) -> Grant:
        return Grant(agent_id=agent_row.id, agent_name="a", allowed=frozenset())

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _fake_agent)
        monkeypatch.setattr(gatekeeper_module, "resolve_grant", _fake_grant)
        server = GatewayServer(
            _Manager(),  # type: ignore[arg-type]
            lambda: _Ctx(),  # type: ignore[arg-type]
            settings=ProxySettings(),
            cursor_key=b"contract-key",
        )
    finally:
        monkeypatch.undo()

    legacy_options = server.server.create_initialization_options()
    assert legacy_options.capabilities.tools is not None
    assert legacy_options.capabilities.tools.list_changed is True

    modern_caps = server.server.get_capabilities(protocol_version="2026-07-28")
    assert modern_caps.tools is not None
    assert modern_caps.tools.list_changed is True

    # The listen handler registration behind the modern flag.
    assert server.server.get_request_handler("subscriptions/listen") is not None


# -- ClientSession downstream surface (mcps/connection.py) ------------------


def test_client_session_message_handler_kwarg_surface() -> None:
    """Pins ``ClientSession(message_handler=...)`` + notification typing.

    Downstream ``notifications/tools/list_changed`` reception rides the
    session's ``message_handler`` tee. If a bump drops the kwarg or stops
    delivering validated ``ToolListChangedNotification`` models to it, the
    gateway's refresh path silently dies -- pin the constructor surface
    here (behaviour is covered in test_list_changed.py).
    """
    params = inspect.signature(ClientSession.__init__).parameters
    assert "message_handler" in params
    assert types.ToolListChangedNotification().method == "notifications/tools/list_changed"
    # The modern listen-stream delivery converts the same model.
    from mcp.shared.subscriptions import ToolsListChanged, event_to_notification

    converted = event_to_notification(ToolsListChanged(), {})
    assert isinstance(converted, types.ToolListChangedNotification)


# -- subscriptions/listen handler + tagged bus (proxy/list_changed.py) ------


async def test_listen_handler_delivers_per_principal() -> None:
    """Pins ``ListenHandler(bus)`` subscription protocol with tagged bus.

    The SDK handler subscribes synchronously inside the listen request
    (where the gateway principal contextvar is the subscribing client's),
    acks first, then forwards bus events as notifications stamped with
    the listen request id. This drives the real handler with a fake ctx
    and asserts per-principal filtering: the other agent's publish never
    reaches this stream.
    """
    from mcp.server.subscriptions import ListenHandler, ToolsListChanged

    from mcp_gateway.proxy import gateway_server as gateway_server_module
    from mcp_gateway.proxy.list_changed import PrincipalTaggedBus
    from mcp_gateway.proxy.rbac import AgentPrincipal

    principal = AgentPrincipal(agent_id=5, agent_name="a", workspace_id=1)
    other = AgentPrincipal(agent_id=6, agent_name="b", workspace_id=1)
    bus = PrincipalTaggedBus(
        principal_provider=gateway_server_module.current_principal.get,
    )
    handler = ListenHandler(bus)

    captured: list[Any] = []
    acked = asyncio.Event()

    class _Session:
        async def send_notification(
            self, notification: Any, related_request_id: Any = None
        ) -> None:
            captured.append((notification, related_request_id))
            if isinstance(notification, types.SubscriptionsAcknowledgedNotification):
                acked.set()

    ctx = SimpleNamespace(request_id=7, session=_Session())
    params = types.SubscriptionsListenRequestParams(
        notifications=types.SubscriptionFilter(tools_list_changed=True)
    )

    token = gateway_server_module.current_principal.set(principal)
    task = asyncio.create_task(handler(ctx, params))  # type: ignore[arg-type]
    gateway_server_module.current_principal.reset(token)
    try:
        await asyncio.wait_for(acked.wait(), timeout=2)
        assert bus.listener_count == 1

        await bus.publish_for((other.agent_id, other.workspace_id), ToolsListChanged())
        await asyncio.sleep(0.05)
        assert not any(isinstance(n, types.ToolListChangedNotification) for n, _ in captured)

        await bus.publish_for((principal.agent_id, principal.workspace_id), ToolsListChanged())
        for _ in range(100):
            if any(isinstance(n, types.ToolListChangedNotification) for n, _ in captured):
                break
            await asyncio.sleep(0.01)
        delivered = [n for n, _ in captured if isinstance(n, types.ToolListChangedNotification)]
        assert len(delivered) == 1
        # Delivered on the listen request's own stream (request-scoped).
        assert [rid for n, rid in captured if isinstance(n, types.ToolListChangedNotification)] == [
            7
        ]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# -- sessionful transport recovery (T27b fix 1, Finding 1) ------------------


def test_foreign_session_rejected_then_fresh_initialize_recovers() -> None:
    """Pins stateful ``StreamableHTTPSessionManager`` session recovery.

    The recovery path every replica restart / wrong-replica routing
    depends on, exercised with the real SDK transport plumbing on two
    independent app instances (two replicas / a restart): a session
    created on instance A is unknown to instance B, whose manager answers
    404 "Session not found"; a fresh initialize on B then works end to
    end. If a bump changes the unknown-session behaviour (e.g. silently
    creating a session, or rejecting the fresh initialize), replica
    failover breaks here first. Client-library re-initialize behaviour
    on top of this 404 remains deploy-smoke verification.
    """
    accept = {"Accept": "application/json, text/event-stream"}
    with TestClient(_sessionful_app()) as replica_a, TestClient(_sessionful_app()) as replica_b:
        init_a = _initialize(replica_a, accept)
        assert init_a.status_code == 200
        session_a = init_a.headers.get("mcp-session-id")
        assert session_a
        headers_a = {**accept, "mcp-session-id": session_a}
        assert (
            replica_a.post(
                "/agent-1",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=headers_a,
            ).status_code
            == 202
        )

        # A's session id presented to B (wrong replica / post-restart): 404.
        foreign = replica_b.post(
            "/agent-1",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=headers_a,
        )
        assert foreign.status_code == 404
        assert "Session not found" in foreign.text

        # Fresh initialize on B recovers fully.
        init_b = _initialize(replica_b, accept)
        assert init_b.status_code == 200
        session_b = init_b.headers.get("mcp-session-id")
        assert session_b and session_b != session_a
        headers_b = {**accept, "mcp-session-id": session_b}
        assert (
            replica_b.post(
                "/agent-1",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=headers_b,
            ).status_code
            == 202
        )
        listed = replica_b.post(
            "/agent-1",
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            headers=headers_b,
        )
        assert listed.status_code == 200
        messages = _sse_messages(listed.text)
        assert [t["name"] for t in messages[0]["result"]["tools"]] == ["contract_tool"]

        # Raw legacy clients that POSTed tools/list without initialize
        # (possible under stateless_http=True) are now rejected: legacy
        # sessionful mode requires initialize + session replay.
        raw = replica_b.post(
            "/agent-1",
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            headers=accept,
        )
        assert raw.status_code == 400
        assert "Missing session ID" in raw.text


def test_modern_sessionless_request_served_without_session() -> None:
    """Pins the modern-era exemption from session affinity (2026-07-28).

    Modern single-exchange requests carry their protocol version in the
    envelope/headers and dispatch before the stateless/stateful split:
    no initialize, no Mcp-Session-Id, and the response carries no session
    id either. This is why sticky routing is only required for
    legacy-handshake clients. If a bump routes modern requests through
    session admission, this fails and the docs exemption must be revisited.
    """
    headers = {
        "Accept": "application/json, text/event-stream",
        "Mcp-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
    }
    body = {
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/list",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }
    with TestClient(_sessionful_app()) as client:
        response = client.post("/agent-1", json=body, headers=headers)
        assert response.status_code == 200
        assert "mcp-session-id" not in response.headers
        assert [t["name"] for t in response.json()["result"]["tools"]] == ["contract_tool"]
