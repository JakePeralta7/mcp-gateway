"""Prompts serving (T31): list/get + G20 embedded gate + list_changed.

Fake seams only (fake manager/handles/downstream sessions, monkeypatched
grant resolution, captured audit rows). No live servers. Patterns mirror
test_resources_serving.py (T30b).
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
from mcp.shared.subscriptions import PromptsListChanged, ResourcesListChanged

from mcp_gateway.audit import schema as audit_schema
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.proxy import gatekeeper as gatekeeper_module
from mcp_gateway.proxy import gateway_server as gateway_server_module
from mcp_gateway.proxy.audit import hash_args
from mcp_gateway.proxy.gateway_server import GatewayServer
from mcp_gateway.proxy.rbac import AgentPrincipal, Grant
from mcp_gateway.proxy.settings import ProxySettings

LEGACY = "2025-11-25"
MODERN = "2026-07-28"

_PRINCIPAL_A = AgentPrincipal(agent_id=5, agent_name="a", workspace_id=1)
_PRINCIPAL_B = AgentPrincipal(agent_id=6, agent_name="b", workspace_id=1)
_PROMPT_NS = "ws__alpha__greet"
_NATIVE = "greet"
_STATIC = "file:///a.txt"
_STATIC_NS = "gw.ws.alpha+file:///a.txt"


def _prompt(name: str = _NATIVE) -> types.Prompt:
    return types.Prompt(
        name=name,
        description=f"Prompt {name}",
        arguments=[
            types.PromptArgument(name="topic", description="The topic", required=True),
            types.PromptArgument(name="style", description="Tone", required=False),
        ],
    )


def _resource(uri: str, name: str = "r") -> types.Resource:
    return types.Resource(name=name, uri=uri)


def _template(uri_template: str, name: str = "t") -> types.ResourceTemplate:
    return types.ResourceTemplate(name=name, uri_template=uri_template)


def _caps() -> types.ServerCapabilities:
    return types.ServerCapabilities(
        resources=types.ResourcesCapability(list_changed=True, subscribe=True),
        prompts=types.PromptsCapability(list_changed=True),
    )


class _DownstreamSession:
    """Fake downstream ClientSession slice used by the fake manager."""

    def __init__(self) -> None:
        self.get_calls: list[tuple[str, Any]] = []
        self.get_kwargs: list[dict[str, Any]] = []
        self.get_result: Any = None
        self.get_exc: Exception | None = None
        self.read_calls: list[str] = []
        self.read_result: Any = None

    async def get_prompt(
        self, name: str, arguments: dict[str, str] | None = None, **kwargs: Any
    ) -> Any:
        self.get_calls.append((name, arguments))
        self.get_kwargs.append(kwargs)
        if self.get_exc is not None:
            raise self.get_exc
        return self.get_result

    async def read_resource(self, uri: str, **_kwargs: Any) -> Any:
        self.read_calls.append(uri)
        return self.read_result


def _handle(
    mcp_id: int = 1,
    slug: str = "alpha",
    *,
    prompts: list[types.Prompt] | None = None,
    resources: list[types.Resource] | None = None,
    templates: list[types.ResourceTemplate] | None = None,
    session: Any = None,
    workspace_id: int = 1,
) -> SimpleNamespace:
    return SimpleNamespace(
        mcp=SimpleNamespace(id=mcp_id, workspace_id=workspace_id, name=slug),
        ws_slug="ws",
        slug=slug,
        tools=[],
        prompts=list(prompts) if prompts is not None else [_prompt()],
        resources=list(resources or []),
        resource_templates=list(templates or []),
        server_capabilities=_caps(),
        resources_list_ttl_ms=5000,
        resources_list_cache_scope="private",
        resource_templates_list_ttl_ms=5000,
        resource_templates_list_cache_scope="private",
        connected=True,
        session=session if session is not None else _DownstreamSession(),
        era="legacy",
        status="connected",
    )


class _FakeManager:
    def __init__(self, handles: list[Any]) -> None:
        self.handles = list(handles)
        self.tools_hook: Any = None
        self.resources_hook: Any = None
        self.prompts_hook: Any = None
        self.get_calls: list[tuple[int, str, Any]] = []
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

    def set_prompts_changed_hook(self, hook: Any) -> None:
        self.prompts_hook = hook

    def fire_prompts_changed(self) -> None:
        assert self.prompts_hook is not None
        self.prompts_hook()

    async def get_prompt(self, handle: Any, name: str, arguments: Any) -> Any:
        self.get_calls.append((handle.mcp.id, name, arguments))
        return await handle.session.get_prompt(name, arguments, allow_input_required=True)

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
    def __init__(self, session_id: str) -> None:
        self._connection = SimpleNamespace(session_id=session_id)
        self.prompt_list_changed_sends = 0
        self.resource_list_changed_sends = 0

    async def send_prompt_list_changed(self) -> None:
        self.prompt_list_changed_sends += 1

    async def send_resource_list_changed(self) -> None:
        self.resource_list_changed_sends += 1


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
        prompts_list_page_size=page_size,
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
        principal_, server._list_prompts(_ctx(session, version=version), params)
    )


async def _get(
    server: GatewayServer,
    principal_: AgentPrincipal,
    session: Any,
    name: str = _PROMPT_NS,
    arguments: dict[str, str] | None = None,
) -> Any:
    params = types.GetPromptRequestParams(name=name, arguments=arguments)
    return await _with_principal(principal_, server._get_prompt(_ctx(session), params))


async def _read(server: GatewayServer, principal_: AgentPrincipal, session: Any, uri: str) -> Any:
    return await _with_principal(
        principal_, server._read_resource(_ctx(session), types.ReadResourceRequestParams(uri=uri))
    )


def _text_result(text: str = "hello", *, description: str = "rendered") -> types.GetPromptResult:
    return types.GetPromptResult(
        description=description,
        messages=[
            types.PromptMessage(role="user", content=types.TextContent(type="text", text=text))
        ],
    )


# -- list serving ---------------------------------------------------------------


async def test_list_visible_namespaced_sorted_passthrough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle(prompts=[_prompt("zeta"), _prompt(), _prompt("alpha-p")])
    server, _manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    result = await _list(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert [p.name for p in result.prompts] == [
        "ws__alpha__alpha-p",
        _PROMPT_NS,
        "ws__alpha__zeta",
    ]
    greet = result.prompts[1]
    assert greet.description == "Prompt greet"
    assert [(a.name, a.required) for a in (greet.arguments or [])] == [
        ("topic", True),
        ("style", False),
    ]
    assert result.next_cursor is None
    assert result.ttl_ms == 0
    assert result.cache_scope == "private"


async def test_list_wildcard_only_and_search_mode_see_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle()
    exact = Grant(agent_id=5, agent_name="a", allowed=frozenset({(1, "greet")}))
    server, _m = _gateway(monkeypatch, [handle], grants={5: exact})
    assert (await _list(server, _PRINCIPAL_A, _AgentSession("s1"))).prompts == []

    search_server, _m2 = _gateway(
        monkeypatch, [handle], grants={5: _grant(5, [1])}, exposure={5: "search"}
    )
    assert (await _list(search_server, _PRINCIPAL_A, _AgentSession("s2"))).prompts == []


async def test_list_paginated_walk_and_invalid_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle(prompts=[_prompt(f"p{i}") for i in range(3)])
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, page_size=2)
    session = _AgentSession("s1")
    page1 = await _list(server, _PRINCIPAL_A, session)
    assert [p.name for p in page1.prompts] == ["ws__alpha__p0", "ws__alpha__p1"]
    assert page1.next_cursor
    page2 = await _list(server, _PRINCIPAL_A, session, cursor=page1.next_cursor)
    assert [p.name for p in page2.prompts] == ["ws__alpha__p2"]
    assert page2.next_cursor is None
    with pytest.raises(MCPError) as excinfo:
        await _list(server, _PRINCIPAL_A, session, cursor="bogus-cursor")
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "invalid cursor"


async def test_list_unauthenticated_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle()
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    result = await server._list_prompts(_ctx(_AgentSession("s1")), None)
    assert result.prompts == []


# -- get serving: happy paths -----------------------------------------------------


async def test_get_text_passthrough_arguments_verbatim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = _text_result("hi there")
    handle = _handle(session=downstream)
    audit: list[dict[str, Any]] = []
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, audit=audit)
    args = {"topic": "roses", "style": "terse"}
    result = await _get(server, _PRINCIPAL_A, _AgentSession("s1"), arguments=args)
    assert manager.get_calls == [(1, _NATIVE, args)]
    assert downstream.get_calls == [(_NATIVE, args)]
    assert result.description == "rendered"
    assert result.messages[0].content.text == "hi there"  # type: ignore[attr-defined]
    assert len(audit) == 1
    assert audit[0]["operation"] == "prompt_get"
    assert audit[0]["status"] == "ok"
    det = audit[0]["details"]
    assert det["prompt"] == _PROMPT_NS
    assert det["arguments"] == {"name": _PROMPT_NS, "arguments": args}
    assert det["result_bytes"] > 0
    assert "embedded_uris" not in det
    assert "hi there" not in repr(audit[0])


async def test_get_embedded_static_rewritten_and_readable_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = types.GetPromptResult(
        description="with embed",
        messages=[
            types.PromptMessage(
                role="user",
                content=types.EmbeddedResource(
                    resource=types.TextResourceContents(uri=_STATIC, text="SECRET-BODY")
                ),
            ),
            types.PromptMessage(
                role="user",
                content=types.ResourceLink(name="doc", uri=_STATIC),
            ),
        ],
    )
    downstream.read_result = types.ReadResourceResult(
        contents=[types.TextResourceContents(uri=_STATIC, text="SECRET-BODY")]
    )
    handle = _handle(resources=[_resource(_STATIC)], session=downstream)
    audit: list[dict[str, Any]] = []
    server, _manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, audit=audit)
    session = _AgentSession("s1")
    result = await _get(server, _PRINCIPAL_A, session, arguments={"topic": "x"})
    embedded = result.messages[0].content
    assert isinstance(embedded, types.EmbeddedResource)
    assert str(embedded.resource.uri) == _STATIC_NS
    assert embedded.resource.text == "SECRET-BODY"  # type: ignore[attr-defined]
    link = result.messages[1].content
    assert isinstance(link, types.ResourceLink)
    assert str(link.uri) == _STATIC_NS
    # The rewritten URI reads back through resources/read.
    read_back = await _read(server, _PRINCIPAL_A, session, _STATIC_NS)
    assert str(read_back.contents[0].uri) == _STATIC_NS
    # Audit: namespaced URIs + byte counts enumerated, bodies absent.
    row = [r for r in audit if r["operation"] == "prompt_get"][0]
    det = row["details"]
    assert det["embedded_uris"] == [_STATIC_NS, _STATIC_NS]
    assert det["embedded_byte_counts"] == [len("SECRET-BODY"), 0]
    assert det["embedded_total_bytes"] == len("SECRET-BODY")
    assert "SECRET-BODY" not in repr(row)


async def test_get_embedded_blob_byte_count_is_decoded_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.EmbeddedResource(
                    resource=types.BlobResourceContents(
                        uri=_STATIC, blob="aGVsbG8=", mime_type="text/plain"
                    )
                ),
            )
        ]
    )
    handle = _handle(resources=[_resource(_STATIC)], session=downstream)
    audit: list[dict[str, Any]] = []
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, audit=audit)
    result = await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    content = result.messages[0].content
    assert isinstance(content, types.EmbeddedResource)
    assert str(content.resource.uri) == _STATIC_NS
    det = audit[0]["details"]
    assert det["embedded_byte_counts"] == [5]  # decoded "hello"
    assert "aGVsbG8" not in repr(det)


async def test_get_embedded_template_match_rewritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.EmbeddedResource(
                    resource=types.TextResourceContents(uri="file:///42", text="answer")
                ),
            )
        ]
    )
    handle = _handle(templates=[_template("file:///{id}")], session=downstream)
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    result = await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    content = result.messages[0].content
    assert isinstance(content, types.EmbeddedResource)
    assert str(content.resource.uri) == "gw.ws.alpha+file:///42"


# -- get serving: G20 gate failures ------------------------------------------------


async def test_get_embedded_cross_owner_namespaced_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    foreign_ns = "gw.ws.beta+file:///b.txt"
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.ResourceLink(name="x", uri=foreign_ns),
            )
        ]
    )
    alpha = _handle(1, "alpha", resources=[_resource(_STATIC)], session=downstream)
    beta = _handle(2, "beta", resources=[_resource("file:///b.txt")])
    audit: list[dict[str, Any]] = []
    # Beta is fully granted too: cross-owner must still deny (owner-pair).
    server, manager = _gateway(
        monkeypatch, [alpha, beta], grants={5: _grant(5, [1, 2])}, audit=audit
    )
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "prompt contains inaccessible embedded resource"
    assert excinfo.value.data == {"name": _PROMPT_NS, "uri": foreign_ns}
    # Downstream get_prompt WAS called; the result was not served.
    assert manager.get_calls == [(1, _NATIVE, None)]
    denied = [r for r in audit if r["operation"] == "prompt_get_denied"]
    assert denied and denied[0]["reason"] == "embedded_cross_owner"
    assert denied[0]["details"]["offending_uri"] == foreign_ns
    assert denied[0]["details"]["offending_uri_hash"] == hash_args({"uri": foreign_ns})


async def test_get_embedded_bare_uri_owned_by_other_mcp_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.EmbeddedResource(
                    resource=types.TextResourceContents(uri="file:///beta-only.txt", text="SECRET")
                ),
            )
        ]
    )
    alpha = _handle(1, "alpha", session=downstream)
    beta = _handle(2, "beta", resources=[_resource("file:///beta-only.txt")])
    audit: list[dict[str, Any]] = []
    server, manager = _gateway(
        monkeypatch, [alpha, beta], grants={5: _grant(5, [1, 2])}, audit=audit
    )
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert excinfo.value.code == types.INVALID_PARAMS
    assert manager.get_calls == [(1, _NATIVE, None)]
    denied = [r for r in audit if r["operation"] == "prompt_get_denied"]
    assert denied and denied[0]["reason"] == "embedded_not_visible"
    assert denied[0]["details"]["offending_uri"] == "gw.ws.alpha+file:///beta-only.txt"
    assert "SECRET" not in repr(denied[0])


async def test_get_embedded_other_owners_template_does_not_authorize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.EmbeddedResource(
                    resource=types.TextResourceContents(uri="file:///42", text="x")
                ),
            )
        ]
    )
    alpha = _handle(1, "alpha", session=downstream)  # no templates of its own
    beta = _handle(2, "beta", templates=[_template("file:///{id}")])
    server, manager = _gateway(monkeypatch, [alpha, beta], grants={5: _grant(5, [1, 2])})
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert excinfo.value.code == types.INVALID_PARAMS
    assert manager.get_calls == [(1, _NATIVE, None)]


async def test_get_embedded_unknown_uri_and_schemeless_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    handle = _handle(resources=[_resource(_STATIC)], session=downstream)
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.ResourceLink(name="x", uri="file:///missing.txt"),
            )
        ]
    )
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, session)
    assert excinfo.value.code == types.INVALID_PARAMS
    downstream.get_result = types.GetPromptResult(
        messages=[
            types.PromptMessage(
                role="user",
                content=types.ResourceLink(name="x", uri="noscheme-blob"),
            )
        ]
    )
    with pytest.raises(MCPError) as excinfo2:
        await _get(server, _PRINCIPAL_A, session)
    assert excinfo2.value.code == types.INVALID_PARAMS
    assert excinfo2.value.data == {"name": _PROMPT_NS, "uri": "noscheme-blob"}


# -- get serving: visibility recheck + coded failures -------------------------------


async def test_get_revoked_between_list_and_get_denied_downstream_never_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_result = _text_result()
    handle = _handle(session=downstream)
    grants = {5: _grant(5, [1])}
    audit: list[dict[str, Any]] = []
    server, manager = _gateway(monkeypatch, [handle], grants=grants, audit=audit)
    listed = await _list(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert [p.name for p in listed.prompts] == [_PROMPT_NS]
    grants[5] = Grant(agent_id=5, agent_name="a", allowed=frozenset())
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "prompt not found"
    assert excinfo.value.data == {"name": _PROMPT_NS}
    assert manager.get_calls == []
    denied = [r for r in audit if r["operation"] == "prompt_get_denied"]
    assert denied and denied[0]["reason"] == "not_visible"


async def test_get_coded_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle()
    foreign = _handle(2, "beta", workspace_id=2)
    foreign.ws_slug = "ws2"
    server, manager = _gateway(monkeypatch, [handle, foreign], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    cases = [
        ("plainname", "invalid prompt name"),
        ("gw.ws.alpha+greet", "invalid prompt name"),
        ("ws__ghost__greet", "invalid prompt name"),
        ("ws2__beta__greet", "invalid prompt name"),
        ("ws__alpha__missing", "prompt not found"),
    ]
    for name, message in cases:
        with pytest.raises(MCPError) as excinfo:
            await _get(server, _PRINCIPAL_A, session, name=name)
        assert excinfo.value.code == types.INVALID_PARAMS, name
        assert excinfo.value.message == message, name
        assert excinfo.value.data == {"name": name}, name
    assert manager.get_calls == []


async def test_get_search_mode_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _handle()
    server, manager = _gateway(
        monkeypatch, [handle], grants={5: _grant(5, [1])}, exposure={5: "search"}
    )
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, _AgentSession("s1"))
    assert excinfo.value.message == "prompt not found"
    assert manager.get_calls == []


async def test_get_unauthenticated(monkeypatch: pytest.MonkeyPatch) -> None:
    server, _m = _gateway(monkeypatch, [_handle()], grants={5: _grant(5, [1])})
    params = types.GetPromptRequestParams(name=_PROMPT_NS)
    with pytest.raises(MCPError) as excinfo:
        await server._get_prompt(_ctx(_AgentSession("s1")), params)
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "unauthenticated"


async def test_get_downstream_missing_required_argument_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    downstream.get_exc = MCPError(
        code=types.INVALID_PARAMS, message="Missing required argument: topic"
    )
    handle = _handle(session=downstream)
    audit: list[dict[str, Any]] = []
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])}, audit=audit)
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, _AgentSession("s1"), arguments={})
    # T30b convention: downstream -32602 normalizes to -32602 not-found.
    assert excinfo.value.code == types.INVALID_PARAMS
    assert excinfo.value.message == "prompt not found"
    assert excinfo.value.data == {"name": _PROMPT_NS}
    assert manager.get_calls == [(1, _NATIVE, {})]
    assert audit[0]["operation"] == "prompt_get_unavailable"
    assert audit[0]["reason"] == "downstream_not_found"


async def test_get_downstream_error_input_required_and_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downstream = _DownstreamSession()
    handle = _handle(session=downstream)
    server, _m = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    session = _AgentSession("s1")
    downstream.get_exc = MCPError(code=types.INTERNAL_ERROR, message="boom")
    with pytest.raises(MCPError) as excinfo:
        await _get(server, _PRINCIPAL_A, session)
    assert excinfo.value.code == types.INTERNAL_ERROR
    downstream.get_exc = None
    downstream.get_result = types.InputRequiredResult(request_state="state")
    with pytest.raises(MCPError) as excinfo2:
        await _get(server, _PRINCIPAL_A, session)
    assert excinfo2.value.code == types.INTERNAL_ERROR
    assert "input required" in excinfo2.value.message
    handle.session = None
    with pytest.raises(MCPError) as excinfo3:
        await _get(server, _PRINCIPAL_A, session)
    assert excinfo3.value.code == types.INTERNAL_ERROR
    assert excinfo3.value.message == "mcp unavailable"


# -- prompts/list_changed ----------------------------------------------------------


async def test_prompts_list_changed_only_affected_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle()
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1]), 6: _grant(6, [])})
    a_session, b_session = _AgentSession("sa"), _AgentSession("sb")
    await _list(server, _PRINCIPAL_A, a_session)
    await _list(server, _PRINCIPAL_B, b_session)
    handle.prompts.append(_prompt("new-one"))
    manager.fire_prompts_changed()
    await server.flush_list_changed_notifications()
    assert a_session.prompt_list_changed_sends == 1
    assert b_session.prompt_list_changed_sends == 0
    # No-op: firing again with no visible change stays silent.
    manager.fire_prompts_changed()
    await server.flush_list_changed_notifications()
    assert a_session.prompt_list_changed_sends == 1


async def test_prompts_list_changed_modern_bus_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _handle()
    server, manager = _gateway(monkeypatch, [handle], grants={5: _grant(5, [1])})
    events: list[Any] = []
    token = gateway_server_module.current_principal.set(_PRINCIPAL_A)
    try:
        server._list_changed_bus.subscribe(events.append)
    finally:
        gateway_server_module.current_principal.reset(token)
    await _list(server, _PRINCIPAL_A, _AgentSession("sm"), version=MODERN)
    handle.prompts.append(_prompt("new-one"))
    manager.fire_prompts_changed()
    await server.flush_list_changed_notifications()
    assert [type(e) for e in events] == [PromptsListChanged]


# -- capability honesty ---------------------------------------------------------------


def test_capability_honesty_per_era(monkeypatch: pytest.MonkeyPatch) -> None:
    server, _m = _gateway(monkeypatch, [], grants={5: _grant(5, [])})
    assert server.server.get_request_handler("prompts/list") is not None
    assert server.server.get_request_handler("prompts/get") is not None
    modern_caps = server.server.get_capabilities(protocol_version=MODERN)
    assert modern_caps.prompts is not None
    assert modern_caps.prompts.list_changed is True
    legacy_caps = server.server.create_initialization_options().capabilities
    assert legacy_caps.prompts is not None
    assert legacy_caps.prompts.list_changed is True
    # Resources honesty unchanged (T30b).
    assert modern_caps.resources is not None
    assert modern_caps.resources.list_changed is True
    assert modern_caps.resources.subscribe is False
    assert legacy_caps.resources is not None
    assert legacy_caps.resources.subscribe is True


# -- manager seams ------------------------------------------------------------


class _Runtime:
    async def remove(self, name: str) -> None:
        return None

    async def remove_volume(self, name: str) -> None:
        return None


async def test_manager_get_prompt_seam_and_disconnected() -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    downstream = _DownstreamSession()
    downstream.get_result = _text_result()
    handle = _handle(session=downstream)
    result = await manager.get_prompt(handle, _NATIVE, {"topic": "x"})
    assert isinstance(result, types.GetPromptResult)
    assert downstream.get_calls == [(_NATIVE, {"topic": "x"})]
    assert downstream.get_kwargs == [{"allow_input_required": True}]
    handle.session = None
    with pytest.raises(RuntimeError):
        await manager.get_prompt(handle, _NATIVE, None)


async def test_manager_fires_prompts_hook_from_shared_seams() -> None:
    from mcp_gateway.mcps.primitives import PrimitivesCapture

    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    fired: list[str] = []
    manager.set_prompts_changed_hook(lambda: fired.append("prompts"))
    manager.set_resources_changed_hook(lambda: fired.append("resources"))
    manager.set_tools_changed_hook(lambda: fired.append("tools"))
    manager._fire_tools_changed()
    assert fired == ["tools", "resources", "prompts"]
    fired.clear()
    handle = _handle()
    capture = PrimitivesCapture(
        server_capabilities=_caps(), prompts=[_prompt()], resources=[_resource(_STATIC)]
    )
    manager._connection_runner.finalize_primitives(handle, capture)  # type: ignore[arg-type]
    assert fired == ["resources", "prompts"]
    assert [p.name for p in handle.prompts] == [_NATIVE]


# -- audit schema + owner hint ------------------------------------------------------------


def test_audit_schema_registers_prompt_get_ops() -> None:
    spec = audit_schema.spec_for("prompt_get")
    assert spec.dataset == "prompt_activity"
    assert spec.object_type == "prompt"
    summary = audit_schema.summary_for(spec)
    assert summary.subject == "prompt"
    for denied in ("prompt_get_denied", "prompt_get_unavailable"):
        assert audit_schema.spec_for(denied).dataset == "prompt_activity"
    row = audit_schema.normalize_event(
        operation="prompt_get",
        status="ok",
        reason=None,
        details={
            "mcp_id": 1,
            "mcp_name": "alpha",
            "prompt": _PROMPT_NS,
            "arguments": {"name": _PROMPT_NS, "arguments": {"topic": "x"}},
        },
        workspace_id=1,
        actor_type="agent",
        actor_id="5",
    )
    assert row["object_name"] == _PROMPT_NS


async def test_json_owner_name_extracts_prompt_name() -> None:
    from mcp_gateway.proxy.http_transport import _json_tool_name

    body = json.dumps(
        {"method": "prompts/get", "params": {"name": _PROMPT_NS, "arguments": {}}}
    ).encode()

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    name, _replay = await _json_tool_name(_receive)
    assert name == _PROMPT_NS


async def test_owner_hint_parses_namespaced_prompt_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_gateway import app_factory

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
    assert await hint(1, _PROMPT_NS) == "replica-b"
    assert seen["ns"] == ("ws", "alpha", 1)
    assert seen["mcp_id"] == 999


# -- fix round 1: modern downstream listen driver forwards prompts changes ------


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


async def _settle(rounds: int = 20) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


async def test_modern_listen_driver_prompts_list_changed_schedules_refresh() -> None:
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
    handle = _handle(session=object())
    handle.era = "modern"
    await manager.downstream_subscribe_resource(handle, _STATIC)
    await _settle()
    # Both caps advertised: the per-stream filter requests both flags.
    assert filters == [(True, True, (_STATIC,))]
    await queue.put(PromptsListChanged())
    await _settle()
    assert refreshed == [1]
    await queue.put(ResourcesListChanged())
    await _settle()
    assert refreshed == [1, 1]
    await manager.downstream_unsubscribe_resource(handle, _STATIC)
    await manager._subscriptions.stop_and_join_listen(handle)


async def test_modern_prompts_only_handle_recapture_updates_inventory() -> None:
    prompts_only_caps = types.ServerCapabilities(prompts=types.PromptsCapability(list_changed=True))

    class _CaptureSession:
        def __init__(self) -> None:
            self.inventory: list[types.Prompt] = [_prompt()]

        @property
        def server_capabilities(self) -> types.ServerCapabilities:
            return prompts_only_caps

        async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
            return types.ListResourcesResult(resources=[])

        async def list_resource_templates(
            self, *, params: Any = None
        ) -> types.ListResourceTemplatesResult:
            return types.ListResourceTemplatesResult(resource_templates=[])

        async def list_prompts(self, *, params: Any = None) -> types.ListPromptsResult:
            return types.ListPromptsResult(prompts=list(self.inventory))

    capture_session = _CaptureSession()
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
    handle = _handle(session=capture_session)
    handle.era = "modern"
    handle.server_capabilities = prompts_only_caps
    await manager._subscriptions.start_listen(handle)
    await _settle()
    # Prompts-only handle: driver starts and requests only the prompts flag.
    assert filters == [(False, True, ())]
    # Downstream prompt inventory changes; the listen event must recapture
    # it into handle.prompts without any reconnect.
    capture_session.inventory = [_prompt("renamed")]
    await queue.put(PromptsListChanged())
    await _settle()
    assert [p.name for p in handle.prompts] == ["renamed"]
    await manager._subscriptions.stop_and_join_listen(handle)
