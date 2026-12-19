"""Agent-edge tools/list wire shape (T27a): ordering, pagination, cache hints.

Service-free tests at the existing fake seams (fake manager + fake DB
factory + monkeypatched grant resolution, as in test_class_grants.py).
Versions come from the installed SDK's own constants
(``mcp.types.version``), never hard-coded expectations about them beyond
the modern/handshake split those constants define.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest
from mcp.shared.exceptions import MCPError
from mcp.types.version import (
    HANDSHAKE_PROTOCOL_VERSIONS,
    LATEST_MODERN_VERSION,
    MODERN_PROTOCOL_VERSIONS,
)
from mcp_types.methods import serialize_server_result

from mcp_gateway.config import settings as app_settings
from mcp_gateway.proxy import gatekeeper as gatekeeper_module
from mcp_gateway.proxy import gateway_server as gateway_server_module
from mcp_gateway.proxy.gatekeeper import Gatekeeper
from mcp_gateway.proxy.gateway_server import GatewayServer
from mcp_gateway.proxy.rbac import AgentPrincipal, Grant
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.proxy.tool_search import ToolSearcher, _to_fastmcp
from mcp_gateway.proxy.tools_list import (
    CACHE_HINTS_META_KEY,
    TOOLS_LIST_PAGE_SIZE,
    CursorCodec,
    InvalidCursorError,
    catalog_fingerprint,
    paginate_tools,
    sort_tools,
    supports_cache_hints,
)

MODERN = LATEST_MODERN_VERSION
LEGACY = "2025-11-25"
_PRINCIPAL = AgentPrincipal(agent_id=5, agent_name="agent", workspace_id=1)


def _tool(
    name: str, *, description: str | None = None, meta: dict[str, Any] | None = None
) -> types.Tool:
    return types.Tool(
        name=name,
        description=description or name,
        input_schema={"type": "object"},
        meta=meta,
    )


def _handle(
    mcp_id: int,
    slug: str,
    tools: list[types.Tool],
    *,
    ttl_ms: int | None = None,
    cache_scope: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        mcp=SimpleNamespace(id=mcp_id, workspace_id=1, name=slug),
        tools=list(tools),
        ws_slug="ws",
        slug=slug,
        list_ttl_ms=ttl_ms,
        list_cache_scope=cache_scope,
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
    def __init__(self, handles: list[Any]) -> None:
        self.handles = list(handles)

    def connected_handles(self) -> list[Any]:
        return list(self.handles)


def _gateway(
    monkeypatch: pytest.MonkeyPatch,
    handles: list[Any],
    *,
    settings: ProxySettings | None = None,
    page_size: int = TOOLS_LIST_PAGE_SIZE,
    cursor_key: bytes | None = b"test-cursor-key",
) -> tuple[GatewayServer, _FakeManager]:
    agent = SimpleNamespace(
        id=5, name="agent", workspace_id=1, policies=[], tool_exposure_mode=None
    )
    grant = Grant(
        agent_id=5,
        agent_name="agent",
        allowed=frozenset({(handle.mcp.id, "*") for handle in handles}),
    )

    async def _fake_agent(db: Any, agent_id: int) -> Any:
        return agent

    async def _fake_grant(db: Any, agent_row: Any, reader: Any = None) -> Grant:
        return grant

    monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _fake_agent)
    monkeypatch.setattr(gatekeeper_module, "resolve_grant", _fake_grant)
    manager = _FakeManager(handles)
    server = GatewayServer(
        manager,  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        settings=settings or ProxySettings(),
        cursor_key=cursor_key,
        tools_list_page_size=page_size,
    )
    return server, manager


@pytest.fixture
def _principal() -> Any:
    token = gateway_server_module.current_principal.set(_PRINCIPAL)
    yield
    gateway_server_module.current_principal.reset(token)


def _ctx(protocol_version: str | None) -> SimpleNamespace:
    return SimpleNamespace(protocol_version=protocol_version)


async def _list(
    server: GatewayServer,
    *,
    version: str | None = MODERN,
    cursor: str | None = None,
) -> types.ListToolsResult:
    params = types.PaginatedRequestParams(cursor=cursor) if cursor is not None else None
    return await server._list_tools(_ctx(version), params)


# -- version constants / gating predicate ------------------------------------


def test_supports_cache_hints_uses_sdk_constants() -> None:
    assert MODERN in MODERN_PROTOCOL_VERSIONS
    assert supports_cache_hints(MODERN) is True
    for version in HANDSHAKE_PROTOCOL_VERSIONS:
        assert supports_cache_hints(version) is False
    # Unknown/missing negotiated versions strip conservatively.
    assert supports_cache_hints(None) is False
    assert supports_cache_hints("") is False
    assert supports_cache_hints("2099-01-01") is False
    assert supports_cache_hints("bogus") is False


# -- deterministic ordering ---------------------------------------------------


async def test_catalog_order_deterministic_under_shuffled_handles(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handles = [
        _handle(7, "bravo", [_tool("zeta"), _tool("alpha")]),
        _handle(8, "alpha", [_tool("mid"), _tool("beta")]),
    ]
    server, manager = _gateway(monkeypatch, handles)

    first = await _list(server)
    manager.handles.reverse()
    for handle in manager.handles:
        handle.tools.reverse()
    second = await _list(server)

    names = [tool.name for tool in first.tools]
    assert names == sorted(names)
    assert [tool.name for tool in second.tools] == names
    # Identical list bytes for the same input set, any handle order.
    assert second.model_dump_json(by_alias=True) == first.model_dump_json(by_alias=True)


def test_sort_tools_key_is_tool_name() -> None:
    tools = [_tool("b"), _tool("a"), _tool("a2")]
    assert [tool.name for tool in sort_tools(tools)] == ["a", "a2", "b"]


# -- pagination ---------------------------------------------------------------


async def test_pagination_walk_via_handler(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handles = [
        _handle(7, "bravo", [_tool("e"), _tool("c")]),
        _handle(8, "alpha", [_tool("d"), _tool("a"), _tool("b")]),
    ]
    server, _manager = _gateway(monkeypatch, handles, page_size=2)

    expected = [
        "ws__alpha__a",
        "ws__alpha__b",
        "ws__alpha__d",
        "ws__bravo__c",
        "ws__bravo__e",
    ]
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        result = await _list(server, cursor=cursor)
        pages += 1
        assert len(result.tools) <= 2
        seen.extend(tool.name for tool in result.tools)
        cursor = result.next_cursor
        if cursor is None:
            break
        assert pages < 10  # walk terminates

    assert seen == expected
    assert len(set(seen)) == len(seen)  # no dupes, no gaps
    assert pages == 3


async def test_handler_page_bounded_by_default_page_size(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    assert TOOLS_LIST_PAGE_SIZE == 100
    handles = [_handle(7, "big", [_tool(f"t{i:03d}") for i in range(150)])]
    server, _manager = _gateway(monkeypatch, handles)

    first = await _list(server)
    assert len(first.tools) == TOOLS_LIST_PAGE_SIZE
    assert first.next_cursor is not None
    second = await _list(server, cursor=first.next_cursor)
    assert len(second.tools) == 50
    assert second.next_cursor is None


def test_paginate_tools_unit_walk() -> None:
    codec = CursorCodec(b"unit-key")
    tools = sort_tools([_tool(name) for name in ["e", "a", "c", "b", "d"]])
    fingerprint = catalog_fingerprint([tool.name for tool in tools])

    page1, cursor = paginate_tools(tools, None, codec=codec, page_size=2)
    assert [tool.name for tool in page1] == ["a", "b"]
    assert cursor is not None
    assert codec.decode(cursor, fingerprint=fingerprint) == "b"

    page2, cursor2 = paginate_tools(tools, cursor, codec=codec, page_size=2)
    assert [tool.name for tool in page2] == ["c", "d"]
    page3, cursor3 = paginate_tools(tools, cursor2, codec=codec, page_size=2)
    assert [tool.name for tool in page3] == ["e"]
    assert cursor3 is None

    # Empty catalog: one empty page, no cursor.
    page, next_cursor = paginate_tools([], None, codec=codec, page_size=2)
    assert page == []
    assert next_cursor is None


# -- invalid cursors ----------------------------------------------------------


async def test_garbage_and_empty_cursors_rejected_coded(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    server, _manager = _gateway(monkeypatch, [_handle(7, "alpha", [_tool("a")])])
    for bad in ["garbage", "", "a.b.c", "x" * 2000]:
        with pytest.raises(MCPError) as excinfo:
            await _list(server, cursor=bad)
        assert excinfo.value.error.code == types.INVALID_PARAMS == -32602


async def test_tampered_and_foreign_cursors_rejected(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handles = [_handle(7, "alpha", [_tool("a"), _tool("b"), _tool("c")])]
    server, _manager = _gateway(monkeypatch, handles, page_size=1)
    first = await _list(server)
    assert first.next_cursor is not None

    tampered = first.next_cursor[:-1] + ("A" if first.next_cursor[-1] != "A" else "B")
    with pytest.raises(MCPError) as excinfo:
        await _list(server, cursor=tampered)
    assert excinfo.value.error.code == -32602

    # A cursor minted under a different signing key is foreign here.
    other, _other_manager = _gateway(
        monkeypatch, handles, page_size=1, cursor_key=b"some-other-key"
    )
    foreign = await _list(other)
    assert foreign.next_cursor is not None
    with pytest.raises(MCPError) as excinfo:
        await _list(server, cursor=foreign.next_cursor)
    assert excinfo.value.error.code == -32602


async def test_cursor_invalidated_by_catalog_change(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handle = _handle(7, "alpha", [_tool("a"), _tool("b"), _tool("c")])
    server, _manager = _gateway(monkeypatch, [handle], page_size=1)
    first = await _list(server)
    assert first.next_cursor is not None

    # Catalog changes between pages: the stale cursor must fail closed
    # (coded) rather than silently skip/duplicate against the new list.
    handle.tools.append(_tool("d"))
    with pytest.raises(MCPError) as excinfo:
        await _list(server, cursor=first.next_cursor)
    assert excinfo.value.error.code == -32602

    # Re-fetching from the beginning works against the new catalog.
    fresh = await _list(server)
    assert [tool.name for tool in fresh.tools] == ["ws__alpha__a"]


def test_codec_picks_up_secret_lazily() -> None:
    """A codec built before any secret exists derives from the secret
    once settings carries one (call-time resolution, no snapshot)."""
    holder: dict[str, str] = {}
    codec = CursorCodec(secret_provider=lambda: holder.get("secret"))
    holder["secret"] = "secret-a"
    cursor = codec.encode(after="ws__alpha__a", fingerprint="fp")
    fresh = CursorCodec(secret_provider=lambda: holder.get("secret"))
    assert fresh.decode(cursor, fingerprint="fp") == "ws__alpha__a"


def test_codec_secret_rotation_fails_closed() -> None:
    holder = {"secret": "secret-a"}
    codec = CursorCodec(secret_provider=lambda: holder.get("secret"))
    cursor = codec.encode(after="ws__alpha__a", fingerprint="fp")
    holder["secret"] = "secret-b"
    with pytest.raises(InvalidCursorError):
        codec.decode(cursor, fingerprint="fp")


def test_codec_random_fallback_stable_across_instances() -> None:
    """No secret anywhere: one process-wide random key, generated once,
    so independent codec instances in this process verify each other."""
    first = CursorCodec(secret_provider=lambda: None)
    cursor = first.encode(after="ws__alpha__a", fingerprint="fp")
    assert CursorCodec(secret_provider=lambda: None).decode(cursor, fingerprint="fp") == (
        "ws__alpha__a"
    )
    assert CursorCodec().decode(cursor, fingerprint="fp") == "ws__alpha__a"


async def test_handler_cursor_survives_secret_pickup_then_rotation(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    """GatewayServer built with no approval_secret configured must pick
    the secret up lazily once settings carries it, and a later rotation
    must fail outstanding cursors closed with -32602 (not silently
    re-key them onto the random construction-time fallback)."""
    handles = [_handle(7, "alpha", [_tool("a"), _tool("b"), _tool("c")])]
    monkeypatch.setattr(app_settings, "approval_secret", "")
    server, _manager = _gateway(monkeypatch, handles, page_size=1, cursor_key=None)

    monkeypatch.setattr(app_settings, "approval_secret", "secret-a")
    first = await _list(server)
    assert first.next_cursor is not None
    second = await _list(server, cursor=first.next_cursor)
    assert [tool.name for tool in second.tools] == ["ws__alpha__b"]

    monkeypatch.setattr(app_settings, "approval_secret", "secret-b")
    with pytest.raises(MCPError) as excinfo:
        await _list(server, cursor=first.next_cursor)
    assert excinfo.value.error.code == -32602


def test_codec_rejects_wrong_fingerprint_and_key() -> None:
    codec = CursorCodec(b"key-one")
    cursor = codec.encode(after="ws__alpha__a", fingerprint="fp-one")
    with pytest.raises(InvalidCursorError):
        codec.decode(cursor, fingerprint="fp-two")
    with pytest.raises(InvalidCursorError):
        CursorCodec(b"key-two").decode(cursor, fingerprint="fp-one")


# -- ttlMs/cacheScope passthrough ---------------------------------------------


async def test_result_level_hints_aggregated_and_private(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handles = [
        _handle(7, "alpha", [_tool("a")], ttl_ms=300000, cache_scope="public"),
        _handle(8, "bravo", [_tool("b")], ttl_ms=60000, cache_scope="private"),
    ]
    server, _manager = _gateway(monkeypatch, handles)

    result = await _list(server)
    # Aggregate TTL is the stalest source; the filtered-per-agent catalog
    # is never "public" even when every downstream declared public.
    assert result.ttl_ms == 60000
    assert result.cache_scope == "private"

    wire = serialize_server_result(
        "tools/list", MODERN, result.model_dump(by_alias=True, mode="json", exclude_none=True)
    )
    assert wire["ttlMs"] == 60000
    assert wire["cacheScope"] == "private"


async def test_per_tool_hints_passthrough_list_and_search_render(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    vendor_tool = _tool("a", description="alpha tool", meta={"vendor": "acme"})
    handles = [
        _handle(7, "alpha", [vendor_tool], ttl_ms=300000, cache_scope="public"),
        _handle(8, "bravo", [_tool("b")], ttl_ms=None, cache_scope=None),
    ]
    server, _manager = _gateway(monkeypatch, handles)

    result = await _list(server)
    by_name = {tool.name: tool for tool in result.tools}
    hinted = by_name["ws__alpha__a"]
    assert hinted.meta is not None
    assert hinted.meta[CACHE_HINTS_META_KEY] == {"ttlMs": 300000, "cacheScope": "public"}
    # The downstream tool's own _meta survives alongside gateway hints.
    assert hinted.meta["vendor"] == "acme"

    # A handle that declared no hints leaves its tools exactly as sent:
    # no gatewayCacheHints key (absence, not a fabricated default).
    plain = by_name["ws__bravo__b"]
    assert not plain.meta or CACHE_HINTS_META_KEY not in plain.meta

    # The _to_fastmcp seam carries the hints into search rendering.
    fast = _to_fastmcp(hinted)
    assert fast.meta is not None
    assert fast.meta[CACHE_HINTS_META_KEY] == {"ttlMs": 300000, "cacheScope": "public"}

    payload = json.loads(ToolSearcher().render([hinted], protocol_version=MODERN))
    assert payload[0]["_meta"][CACHE_HINTS_META_KEY] == {
        "ttlMs": 300000,
        "cacheScope": "public",
    }
    assert payload[0]["_meta"]["vendor"] == "acme"
    # Markdown rendering never emits _meta, so it cannot leak the hints.
    markdown = ToolSearcher(result_format="markdown").render([hinted], protocol_version=MODERN)
    assert "ttlMs" not in markdown
    assert CACHE_HINTS_META_KEY not in markdown


async def test_search_call_rendering_carries_and_gates_hints(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handles = [
        _handle(
            7,
            "alpha",
            [_tool("fetch_url", description="Fetch a URL")],
            ttl_ms=12345,
            cache_scope="private",
        )
    ]
    server, _manager = _gateway(monkeypatch, handles)
    gatekeeper = server.gatekeeper

    modern = await gatekeeper.call_tool(
        _PRINCIPAL,
        "gateway__search_tools",
        {"query": "fetch URL"},
        protocol_version=MODERN,
    )
    assert modern.status == "ok"
    text = modern.result.content[0].text  # type: ignore[attr-defined]
    assert '"ttlMs": 12345' in text
    assert CACHE_HINTS_META_KEY in text

    legacy = await gatekeeper.call_tool(
        _PRINCIPAL,
        "gateway__search_tools",
        {"query": "fetch URL"},
        protocol_version=LEGACY,
    )
    legacy_text = legacy.result.content[0].text  # type: ignore[attr-defined]
    assert "ttlMs" not in legacy_text
    assert CACHE_HINTS_META_KEY not in legacy_text


# -- version gating -----------------------------------------------------------


@pytest.mark.parametrize("version", [LEGACY, "2025-06-18", None, "2099-01-01", "bogus"])
async def test_legacy_and_unknown_clients_get_pre_t27a_tool_shape(
    monkeypatch: pytest.MonkeyPatch, _principal: Any, version: str | None
) -> None:
    handles = [_handle(7, "alpha", [_tool("a")], ttl_ms=300000, cache_scope="public")]
    server, _manager = _gateway(monkeypatch, handles)

    result = await _list(server, version=version)
    for tool in result.tools:
        assert not tool.meta or CACHE_HINTS_META_KEY not in tool.meta
        dumped = tool.model_dump(by_alias=True, exclude_none=True)
        assert "ttlMs" not in dumped
        assert "cacheScope" not in dumped


async def test_wire_shape_gating_via_sdk_serializer(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    """The SDK runner sieves result-level fields per version on the wire."""
    handles = [_handle(7, "alpha", [_tool("a")], ttl_ms=300000, cache_scope="public")]
    server, _manager = _gateway(monkeypatch, handles)

    legacy_result = await _list(server, version=LEGACY)
    legacy_wire = serialize_server_result(
        "tools/list",
        LEGACY,
        legacy_result.model_dump(by_alias=True, mode="json", exclude_none=True),
    )
    assert "ttlMs" not in legacy_wire
    assert "cacheScope" not in legacy_wire
    assert "resultType" not in legacy_wire

    modern_result = await _list(server, version=MODERN)
    modern_wire = serialize_server_result(
        "tools/list",
        MODERN,
        modern_result.model_dump(by_alias=True, mode="json", exclude_none=True),
    )
    assert modern_wire["ttlMs"] == 300000
    assert modern_wire["cacheScope"] == "private"


@pytest.mark.parametrize("version", [LEGACY, None, "2099-01-01"])
def test_search_rendering_gated_for_legacy_and_unknown(version: str | None) -> None:
    tool = Gatekeeper._namespaced_tool(
        "ws",
        "alpha",
        _tool("a", meta={"vendor": "acme"}),
        cache_ttl_ms=999,
        cache_scope="private",
    )
    payload = json.loads(ToolSearcher().render([tool], protocol_version=version))
    assert payload[0]["_meta"] == {"vendor": "acme"}


# -- absence when native lacks hints ------------------------------------------


async def test_no_hints_when_native_declares_none(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    server, _manager = _gateway(monkeypatch, [_handle(7, "alpha", [_tool("a")])])

    result = await _list(server)
    # Per-tool: nothing fabricated.
    assert result.tools[0].meta is None
    # Result level (modern wire must carry the fields): conservative
    # immediately-stale private, matching the SDK's own defaults.
    assert result.ttl_ms == 0
    assert result.cache_scope == "private"


def test_namespaced_tool_without_hints_preserves_meta_exactly() -> None:
    namespaced = Gatekeeper._namespaced_tool("ws", "alpha", _tool("a", meta={"vendor": "acme"}))
    assert namespaced.meta == {"vendor": "acme"}


# -- synthetic search tools ----------------------------------------------------


async def test_synthetic_tools_carry_no_per_tool_hints(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    """Spec decision: ttlMs/cacheScope are result-level, never Tool fields.

    The synthetic search tools therefore declare no per-tool hints; their
    freshness is the catalog's, expressed once on the ListToolsResult in
    search mode (private, aggregated TTL).
    """
    handles = [_handle(7, "alpha", [_tool("a")], ttl_ms=120000, cache_scope="public")]
    server, _manager = _gateway(
        monkeypatch,
        handles,
        settings=ProxySettings(tool_exposure_mode="search"),
        page_size=1,
    )

    first = await _list(server)
    assert [tool.name for tool in first.tools] == ["gateway__call_tool"]
    assert first.ttl_ms == 120000
    assert first.cache_scope == "private"

    second = await _list(server, cursor=first.next_cursor)
    assert [tool.name for tool in second.tools] == ["gateway__search_tools"]
    assert second.next_cursor is None

    for tool in [*first.tools, *second.tools]:
        dumped = tool.model_dump(by_alias=True, exclude_none=True)
        assert "ttlMs" not in dumped
        assert "cacheScope" not in dumped
        assert not tool.meta or CACHE_HINTS_META_KEY not in tool.meta


async def test_search_mode_pinned_tools_sorted_with_synthetics(
    monkeypatch: pytest.MonkeyPatch, _principal: Any
) -> None:
    handles = [_handle(7, "alpha", [_tool("pinned"), _tool("hidden")], ttl_ms=5000)]
    server, _manager = _gateway(
        monkeypatch,
        handles,
        settings=ProxySettings(
            tool_exposure_mode="search",
            tool_search_always_visible="ws__alpha__pinned",
        ),
    )
    result = await _list(server)
    assert [tool.name for tool in result.tools] == [
        "gateway__call_tool",
        "gateway__search_tools",
        "ws__alpha__pinned",
    ]
