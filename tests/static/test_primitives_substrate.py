"""Primitives substrate (T30a): capture, namespacing, visibility, cursors.

Fake-seam tests only (fake client sessions, fake managers/handles,
monkeypatched grant resolution -- the test_tools_list/test_list_changed
patterns). No live servers: agent-edge resources/prompts handlers stay
absent until T30b/T31, which the last test pins.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest

from mcp_gateway.mcps import connection as connection_module
from mcp_gateway.mcps.connection import McpConnection, StdioMcpConnection
from mcp_gateway.mcps.handle import McpHandle
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.primitives import (
    PRIMITIVES_CAPTURE_MAX_ITEMS_PER_LIST,
    PRIMITIVES_CAPTURE_MAX_PAGES,
    InvalidPromptNameError,
    InvalidResourceUriError,
    PrimitivesCapture,
    capture_primitives,
    is_namespaceable_uri,
    namespace_prompt_name,
    namespace_resource_uri,
    parse_namespaced_prompt_name,
    parse_namespaced_uri,
    strip_prompt_namespace,
    strip_resource_namespace,
    template_matches,
    uri_matches_inventory,
)
from mcp_gateway.mcps.runtime import ContainerConfig
from mcp_gateway.proxy import gatekeeper as gatekeeper_module
from mcp_gateway.proxy.gatekeeper import Gatekeeper
from mcp_gateway.proxy.gateway_server import GatewayServer
from mcp_gateway.proxy.rbac import AgentPrincipal, Grant
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.proxy.tools_list import (
    CursorCodec,
    InvalidCursorError,
    paginate_prompts,
    paginate_resources,
    paginate_tools,
    prompts_cursor_codec,
    resources_cursor_codec,
    tools_cursor_codec,
)

_PRINCIPAL = AgentPrincipal(agent_id=5, agent_name="agent", workspace_id=1)


def _resource(uri: str, name: str = "r") -> types.Resource:
    return types.Resource(name=name, uri=uri)


def _template(uri_template: str, name: str = "t") -> types.ResourceTemplate:
    return types.ResourceTemplate(name=name, uri_template=uri_template)


def _prompt(name: str) -> types.Prompt:
    return types.Prompt(name=name)


def _caps(*, resources: bool = True, prompts: bool = True) -> types.ServerCapabilities:
    return types.ServerCapabilities(
        resources=types.ResourcesCapability(list_changed=True, subscribe=True)
        if resources
        else None,
        prompts=types.PromptsCapability(list_changed=True) if prompts else None,
    )


class _PagedSession:
    """Fake downstream session serving paginated primitive lists."""

    def __init__(
        self,
        *,
        capabilities: types.ServerCapabilities | None,
        resources: list[types.Resource] | None = None,
        templates: list[types.ResourceTemplate] | None = None,
        prompts: list[types.Prompt] | None = None,
        page_size: int = 2,
        fail: set[str] | None = None,
    ) -> None:
        self._caps = capabilities
        self._resources = list(resources or [])
        self._templates = list(templates or [])
        self._prompts = list(prompts or [])
        self._page_size = page_size
        self._fail = fail or set()
        self.calls: list[tuple[str, str | None]] = []

    @property
    def server_capabilities(self) -> types.ServerCapabilities | None:
        return self._caps

    def _page(self, kind: str, items: list[Any], params: Any) -> tuple[list[Any], str | None]:
        if kind in self._fail:
            raise RuntimeError(f"{kind} exploded")
        start = int(params.cursor) if params is not None and params.cursor else 0
        chunk = items[start : start + self._page_size]
        nxt = start + self._page_size
        return chunk, (str(nxt) if nxt < len(items) else None)

    async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
        self.calls.append(("resources", params.cursor if params else None))
        chunk, nxt = self._page("resources", self._resources, params)
        return types.ListResourcesResult(resources=chunk, next_cursor=nxt)

    async def list_resource_templates(self, *, params: Any = None) -> Any:
        self.calls.append(("templates", params.cursor if params else None))
        chunk, nxt = self._page("templates", self._templates, params)
        return types.ListResourceTemplatesResult(resource_templates=chunk, next_cursor=nxt)

    async def list_prompts(self, *, params: Any = None) -> types.ListPromptsResult:
        self.calls.append(("prompts", params.cursor if params else None))
        chunk, nxt = self._page("prompts", self._prompts, params)
        return types.ListPromptsResult(prompts=chunk, next_cursor=nxt)


# -- capture --------------------------------------------------------------------


async def test_capture_walks_all_pages_and_stores_capabilities() -> None:
    session = _PagedSession(
        capabilities=_caps(),
        resources=[_resource(f"file:///{i}") for i in range(5)],
        templates=[_template(f"db://{{id{i}}}") for i in range(3)],
        prompts=[_prompt(f"p{i}") for i in range(3)],
        page_size=2,
    )
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert capture.server_capabilities is not None
    assert capture.server_capabilities.resources is not None
    assert [r.uri for r in capture.resources] == [f"file:///{i}" for i in range(5)]
    assert len(capture.resource_templates) == 3
    assert [p.name for p in capture.prompts] == ["p0", "p1", "p2"]
    assert capture.errors == {}
    # Multi-page consumption actually followed cursors.
    assert ("resources", "2") in session.calls
    assert ("resources", "4") in session.calls


async def test_capture_skips_unadvertised_primitives() -> None:
    session = _PagedSession(
        capabilities=_caps(resources=True, prompts=False),
        resources=[_resource("file:///a")],
        prompts=[_prompt("never-fetched")],
    )
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert [r.uri for r in capture.resources] == ["file:///a"]
    assert capture.prompts == []
    assert capture.errors == {}
    assert all(kind != "prompts" for kind, _ in session.calls)


async def test_capture_failure_degrades_per_primitive() -> None:
    session = _PagedSession(
        capabilities=_caps(),
        resources=[_resource("file:///a")],
        prompts=[_prompt("ok")],
        fail={"resources"},
    )
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert capture.resources == []
    assert "resources" in capture.errors
    assert "exploded" in capture.errors["resources"]
    # The healthy primitive is unaffected by its sibling's failure.
    assert [p.name for p in capture.prompts] == ["ok"]


async def test_capture_unknown_capabilities_recorded_not_advertised() -> None:
    session = _PagedSession(capabilities=None, resources=[_resource("file:///a")])
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert capture.server_capabilities is None
    assert capture.resources == []
    assert "capabilities" in capture.errors
    assert session.calls == []


async def test_capture_capability_property_raising_degrades() -> None:
    class _RaisingSession(_PagedSession):
        @property
        def server_capabilities(self) -> Any:
            raise RuntimeError("caps exploded")

    session = _RaisingSession(capabilities=_caps(), resources=[_resource("file:///a")])
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert capture.server_capabilities is None
    assert "caps exploded" in capture.errors["capabilities"]
    assert capture.resources == []


async def test_capture_bound_aborts_instead_of_truncating() -> None:
    session = _PagedSession(
        capabilities=_caps(),
        resources=[_resource(f"file:///{i}") for i in range(5)],
        page_size=2,
    )
    capture = await capture_primitives(session, max_items_per_list=3)  # type: ignore[arg-type]
    assert capture.resources == []
    assert "exceeded the bound" in capture.errors["resources"]


async def test_capture_repeated_cursor_aborts() -> None:
    class _LoopingSession(_PagedSession):
        async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
            return types.ListResourcesResult(resources=[_resource("file:///a")], next_cursor="loop")

    session = _LoopingSession(capabilities=_caps(), prompts=[_prompt("ok")])
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert capture.resources == []
    assert "repeated pagination cursor" in capture.errors["resources"]
    assert [p.name for p in capture.prompts] == ["ok"]


def test_capture_bound_constant_is_stated() -> None:
    assert PRIMITIVES_CAPTURE_MAX_ITEMS_PER_LIST == 10_000
    # Page bound must cover the item bound so a legitimate
    # one-item-per-page walk of a maximal inventory still completes.
    assert PRIMITIVES_CAPTURE_MAX_PAGES == 10_000
    assert PRIMITIVES_CAPTURE_MAX_PAGES >= PRIMITIVES_CAPTURE_MAX_ITEMS_PER_LIST


async def test_capture_endless_empty_pages_abort_via_page_bound() -> None:
    class _EndlessEmptySession(_PagedSession):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.page_calls = 0

        async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
            self.page_calls += 1
            return types.ListResourcesResult(resources=[], next_cursor=f"fresh-{self.page_calls}")

    session = _EndlessEmptySession(capabilities=_caps(), prompts=[_prompt("ok")], fail=set())
    capture = await capture_primitives(session)  # type: ignore[arg-type]
    assert capture.resources == []
    assert "exceeded the bound" in capture.errors["resources"]
    assert "pages" in capture.errors["resources"]
    assert session.page_calls == PRIMITIVES_CAPTURE_MAX_PAGES + 1
    assert [p.name for p in capture.prompts] == ["ok"]


async def test_capture_page_bound_param_degrades() -> None:
    class _EndlessEmptySession(_PagedSession):
        async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
            seen = params.cursor if params is not None else "start"
            return types.ListResourcesResult(resources=[], next_cursor=f"c-{seen}")

    session = _EndlessEmptySession(capabilities=_caps())
    capture = await capture_primitives(session, max_pages_per_list=3)  # type: ignore[arg-type]
    assert capture.resources == []
    assert "bound of 3 pages" in capture.errors["resources"]


# -- connect-path capture (connection template, fake ClientSession) ------------


class _FakeRuntime:
    async def ensure_image(self, cfg: Any) -> None:
        return None


class _FakeClientSession:
    """ClientSession stand-in: capabilities + tools + primitive lists."""

    def __init__(
        self,
        read: Any,
        write: Any,
        *,
        modern: bool = False,
        fail_resources: bool = False,
    ) -> None:
        self.modern = modern
        self.fail_resources = fail_resources
        self._caps: types.ServerCapabilities | None = None
        self.protocol_version: str | None = None

    async def __aenter__(self) -> _FakeClientSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def discover(self) -> None:
        if not self.modern:
            raise RuntimeError("no server/discover")
        self._caps = _caps()
        self.protocol_version = "2026-07-28"

    async def initialize(self) -> None:
        self._caps = _caps()
        self.protocol_version = "2025-11-25"

    @property
    def server_capabilities(self) -> types.ServerCapabilities | None:
        return self._caps

    async def list_tools(self) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[types.Tool(name="echo", input_schema={"type": "object"})]
        )

    async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
        if self.fail_resources:
            raise RuntimeError("resources exploded")
        start = int(params.cursor) if params is not None and params.cursor else 0
        all_items = [_resource("file:///a"), _resource("file:///b"), _resource("file:///c")]
        chunk = all_items[start : start + 2]
        nxt = start + 2
        return types.ListResourcesResult(
            resources=chunk, next_cursor=str(nxt) if nxt < len(all_items) else None
        )

    async def list_resource_templates(self, *, params: Any = None) -> Any:
        return types.ListResourceTemplatesResult(resource_templates=[_template("db://{id}")])

    async def list_prompts(self, *, params: Any = None) -> types.ListPromptsResult:
        return types.ListPromptsResult(prompts=[_prompt("greet")])


class _FakeConnection(McpConnection):
    @asynccontextmanager
    async def _open_transport(self) -> Any:
        yield (object(), object())


def _cfg() -> Any:
    return SimpleNamespace(image_ref=lambda: "example/mcp")


async def test_connect_captures_primitives_both_eras(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for modern in (False, True):

        def _factory(
            read: Any, write: Any, _modern: bool = modern, **kwargs: Any
        ) -> _FakeClientSession:
            return _FakeClientSession(read, write, modern=_modern)

        monkeypatch.setattr(connection_module, "ClientSession", _factory)
        conn = _FakeConnection(_FakeRuntime(), _cfg(), "mcp-gw-ws-fake", "ws", skip_preflight=True)
        async with conn.connect() as result:
            assert result.era == ("modern" if modern else "legacy")
            assert [t.name for t in result.tools] == ["echo"]
            assert result.primitives.server_capabilities is not None
            assert result.primitives.server_capabilities.resources is not None
            assert [r.uri for r in result.primitives.resources] == [
                "file:///a",
                "file:///b",
                "file:///c",
            ]
            assert [p.name for p in result.primitives.prompts] == ["greet"]
            assert result.primitives.errors == {}


async def test_connect_endless_empty_pages_never_blocks_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _EndlessSession(_FakeClientSession):
        def __init__(self, read: Any, write: Any, **kwargs: Any) -> None:
            super().__init__(read, write, **kwargs)
            self.page_calls = 0

        async def list_resources(self, *, params: Any = None) -> types.ListResourcesResult:
            self.page_calls += 1
            return types.ListResourcesResult(resources=[], next_cursor=f"fresh-{self.page_calls}")

    monkeypatch.setattr(
        connection_module,
        "ClientSession",
        lambda read, write, **kw: _EndlessSession(read, write),
    )
    conn = _FakeConnection(_FakeRuntime(), _cfg(), "mcp-gw-ws-fake", "ws", skip_preflight=True)
    async with conn.connect() as result:
        assert [t.name for t in result.tools] == ["echo"]
        assert result.primitives.resources == []
        assert "pages" in result.primitives.errors["resources"]
        assert [p.name for p in result.primitives.prompts] == ["greet"]


async def test_connect_capture_failure_never_blocks_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        connection_module,
        "ClientSession",
        lambda read, write, **kw: _FakeClientSession(read, write, fail_resources=True),
    )
    conn = _FakeConnection(_FakeRuntime(), _cfg(), "mcp-gw-ws-fake", "ws", skip_preflight=True)
    async with conn.connect() as result:
        assert [t.name for t in result.tools] == ["echo"]
        assert result.primitives.resources == []
        assert "resources" in result.primitives.errors
        assert [p.name for p in result.primitives.prompts] == ["greet"]


# -- manager finalize + refresh --------------------------------------------------


class _ManagerRuntime:
    async def remove(self, name: str) -> None:
        return None

    async def remove_volume(self, name: str) -> None:
        return None


def _manager_handle() -> Any:
    return McpHandle(
        mcp=SimpleNamespace(id=1, workspace_id=1, name="alpha"),  # type: ignore[arg-type]
        slug="alpha",
        ws_slug="ws",
    )


def test_finalize_stores_capture_and_filters() -> None:
    manager = McpManager(runtime=_ManagerRuntime())  # type: ignore[arg-type]
    handle = _manager_handle()
    capture = PrimitivesCapture(
        server_capabilities=_caps(),
        resources=[
            _resource("file:///good"),
            _resource("just-a-path"),  # schemeless: dropped at finalize
            _resource("file:///good"),  # duplicate: collapsed
        ],
        resource_templates=[
            _template("file:///{id}"),
            _template("no-scheme/{id}"),  # schemeless: dropped
        ],
        prompts=[_prompt("greet"), _prompt(""), _prompt("greet")],
        errors={"prompts": "recorded earlier"},
    )
    manager._connection_runner.finalize_primitives(handle, capture)
    assert handle.server_capabilities is not None
    assert [r.uri for r in handle.resources] == ["file:///good"]
    assert [t.uri_template for t in handle.resource_templates] == ["file:///{id}"]
    assert [p.name for p in handle.prompts] == ["greet"]
    assert handle.primitives_capture_errors == {"prompts": "recorded earlier"}
    assert set(handle.resource_definition_hashes or {}) == {"file:///good"}
    assert set(handle.prompt_definition_hashes or {}) == {"greet"}


async def test_refresh_recaptures_on_advice_and_skips_disconnected() -> None:
    manager = McpManager(runtime=_ManagerRuntime())  # type: ignore[arg-type]
    handle = _manager_handle()
    handle.status = "connected"
    handle.session = _PagedSession(  # type: ignore[assignment]
        capabilities=_caps(),
        resources=[_resource("file:///new")],
        prompts=[_prompt("new-prompt")],
    )
    assert await manager._connection_runner.refresh_primitives(handle) is True
    assert [r.uri for r in handle.resources] == ["file:///new"]
    assert [p.name for p in handle.prompts] == ["new-prompt"]

    handle.status = "failed"
    assert await manager._connection_runner.refresh_primitives(handle) is False
    assert [r.uri for r in handle.resources] == ["file:///new"]


async def test_downstream_message_handler_dispatches_per_primitive() -> None:
    fired: list[str] = []
    conn = StdioMcpConnection(
        _ManagerRuntime(),  # type: ignore[arg-type]
        ContainerConfig(image="example/mcp"),
        "alpha",
        "ws",
        tools_list_changed_handler=lambda: fired.append("tools"),
        resources_list_changed_handler=lambda: fired.append("resources"),
        prompts_list_changed_handler=lambda: fired.append("prompts"),
    )
    await conn._downstream_message_handler(types.ResourceListChangedNotification())
    await conn._downstream_message_handler(types.PromptListChangedNotification())
    await conn._downstream_message_handler(
        types.ResourceUpdatedNotification(
            params=types.ResourceUpdatedNotificationParams(uri="file:///a")
        )
    )
    await conn._downstream_message_handler(types.ToolListChangedNotification())
    assert fired == ["resources", "prompts", "tools"]


# -- namespacing ------------------------------------------------------------------


def test_resource_namespacing_round_trip_byte_identical() -> None:
    cases = [
        ("ws", "alpha", "file:///etc/hosts"),
        ("acme-eu", "db", "postgres://host/db"),
        ("acme", "eu-db", "memory:entities"),
        ("ws", "alpha", "git+ssh://git@example.com/repo.git"),
        ("ws", "alpha", "file:///{id}/meta"),
        ("ws", "alpha", "weird+plus+plus://x"),
    ]
    for ws_slug, mcp_slug, original in cases:
        namespaced = namespace_resource_uri(ws_slug, mcp_slug, original)
        assert namespaced == f"gw.{ws_slug}.{mcp_slug}+{original}"
        parsed = parse_namespaced_uri(namespaced)
        assert parsed is not None
        assert (parsed.ws_slug, parsed.mcp_slug) == (ws_slug, mcp_slug)
        assert parsed.original_uri == original
        assert strip_resource_namespace(namespaced) == original


def test_resource_namespacing_ambiguity_regression() -> None:
    # The round-0 "-" separator made these two owners indistinguishable;
    # the "." separator keeps them structurally distinct.
    a = namespace_resource_uri("acme-eu", "db", "file:///x")
    b = namespace_resource_uri("acme", "eu-db", "file:///x")
    assert a != b
    parsed_a = parse_namespaced_uri(a)
    parsed_b = parse_namespaced_uri(b)
    assert parsed_a is not None and (parsed_a.ws_slug, parsed_a.mcp_slug) == ("acme-eu", "db")
    assert parsed_b is not None and (parsed_b.ws_slug, parsed_b.mcp_slug) == ("acme", "eu-db")


@pytest.mark.parametrize(
    "uri",
    [
        "file:///x",  # not namespaced at all
        "gw.ws.alpha",  # no +, no colon
        "gw.ws.alpha+file",  # no colon
        "gw.ws+file:///x",  # only one slug segment
        "gw.a.b.c+file:///x",  # three slug segments
        "gw.WS.alpha+file:///x",  # slug charset violation
        "gw.ws.alpha+/-rest",  # empty original scheme
        "gw..alpha+file:///x",  # empty workspace slug
        "other.ws.alpha+file:///x",  # wrong prefix
    ],
)
def test_parse_namespaced_uri_rejects_malformed(uri: str) -> None:
    assert parse_namespaced_uri(uri) is None
    with pytest.raises(InvalidResourceUriError) as excinfo:
        strip_resource_namespace(uri)
    assert excinfo.value.reason == "malformed"


@pytest.mark.parametrize(
    "uri,expected",
    [
        ("file:///x", True),
        ("memory:entities", True),
        ("git+ssh://h/r", True),
        ("file:///{id}", True),
        ("just-a-path", False),
        ("/absolute/path", False),
        ("://x", False),
        ("1abc://x", False),
        ("", False),
    ],
)
def test_is_namespaceable_uri(uri: str, expected: bool) -> None:
    assert is_namespaceable_uri(uri) is expected


def test_prompt_namespacing_round_trip() -> None:
    namespaced = namespace_prompt_name("ws", "alpha", "a__b")
    assert namespaced == "ws__alpha__a__b"
    parsed = parse_namespaced_prompt_name(namespaced)
    assert parsed is not None
    assert (parsed.ws_slug, parsed.mcp_slug, parsed.original_name) == ("ws", "alpha", "a__b")
    assert strip_prompt_namespace(namespaced) == "a__b"
    assert parse_namespaced_prompt_name("ws__alpha__") is None
    assert parse_namespaced_prompt_name("only-one") is None
    assert parse_namespaced_prompt_name("WS__alpha__x") is None
    with pytest.raises(InvalidPromptNameError) as excinfo:
        strip_prompt_namespace("only-one")
    assert excinfo.value.reason == "malformed"


def test_template_matching() -> None:
    assert template_matches("file:///{id}", "file:///abc")
    assert not template_matches("file:///{id}", "file:///a/b")
    assert not template_matches("file:///{id}", "file:///")
    assert template_matches("db://{host}/{name}", "db://h1/table1")
    assert not template_matches("db://{host}/{name}", "db://h1")
    assert template_matches("memory:entities", "memory:entities")
    assert not template_matches("file:///{id", "file:///abc")  # malformed: unclosed
    assert not template_matches("file:///{}", "file:///abc")  # malformed: empty var
    assert uri_matches_inventory("file:///x", ["file:///x"], [])
    assert uri_matches_inventory("file:///y", ["file:///x"], ["file:///{id}"])
    assert not uri_matches_inventory("other:///y", ["file:///x"], ["file:///{id}"])


# -- visibility + owner resolution (gatekeeper seam) ------------------------------


class _FakeCtx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeFactory:
    def __call__(self) -> _FakeCtx:
        return _FakeCtx()


class _FakePrimitiveManager:
    def __init__(self, handles: list[Any]) -> None:
        self.handles = list(handles)

    def connected_handles(self) -> list[Any]:
        return list(self.handles)

    def handle_by_namespace(self, ws_slug: str, mcp_slug_: str) -> Any:
        for handle in self.handles:
            if handle.ws_slug == ws_slug and handle.slug == mcp_slug_:
                return handle
        return None


def _prim_handle(
    mcp_id: int = 7,
    slug: str = "alpha",
    *,
    workspace_id: int = 1,
    capabilities: Any = "both",
    resources: list[types.Resource] | None = None,
    templates: list[types.ResourceTemplate] | None = None,
    prompts: list[types.Prompt] | None = None,
) -> Any:
    if capabilities == "both":
        caps: Any = _caps()
    elif capabilities == "resources-only":
        caps = _caps(resources=True, prompts=False)
    elif capabilities == "none":
        caps = None
    else:
        caps = types.ServerCapabilities()
    return SimpleNamespace(
        mcp=SimpleNamespace(id=mcp_id, workspace_id=workspace_id, name=slug),
        ws_slug="ws",
        slug=slug,
        server_capabilities=caps,
        resources=list(resources or []),
        resource_templates=list(templates or []),
        prompts=list(prompts or []),
        tools=[],
    )


def _gatekeeper(
    monkeypatch: pytest.MonkeyPatch,
    handles: list[Any],
    *,
    grant: Grant,
    agent_row: Any = "default",
) -> Gatekeeper:
    if agent_row == "default":
        agent_row = SimpleNamespace(
            id=5, name="agent", workspace_id=1, policies=[], tool_exposure_mode=None
        )

    async def _fake_agent(db: Any, agent_id: int) -> Any:
        return agent_row

    async def _fake_grant(db: Any, _agent: Any, reader: Any = None) -> Grant:
        return grant

    monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _fake_agent)
    monkeypatch.setattr(gatekeeper_module, "resolve_grant", _fake_grant)
    return Gatekeeper(
        _FakePrimitiveManager(handles),  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        settings=ProxySettings(),
    )


def _grant_for(mcp_id: int = 7) -> Grant:
    return Grant(agent_id=5, agent_name="agent", allowed=frozenset({(mcp_id, "*")}))


async def test_visibility_wildcard_grant_namespaces_and_sorts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _prim_handle(
        resources=[_resource("file:///b"), _resource("file:///a")],
        templates=[_template("db://{id}")],
        prompts=[_prompt("zeta"), _prompt("alpha-p")],
    )
    gk = _gatekeeper(monkeypatch, [handle], grant=_grant_for())
    resources, templates = await gk.list_visible_resources(_PRINCIPAL)
    prompts = await gk.list_visible_prompts(_PRINCIPAL)
    assert [r.uri for r in resources] == ["gw.ws.alpha+file:///a", "gw.ws.alpha+file:///b"]
    assert [t.uri_template for t in templates] == ["gw.ws.alpha+db://{id}"]
    assert [p.name for p in prompts] == ["ws__alpha__alpha-p", "ws__alpha__zeta"]
    # Stored inventory is never mutated by namespacing copies.
    assert [r.uri for r in handle.resources] == ["file:///b", "file:///a"]


async def test_visibility_exact_and_class_grants_expose_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _prim_handle(
        resources=[_resource("file:///a")],
        prompts=[_prompt("p")],
    )
    exact = Grant(agent_id=5, agent_name="agent", allowed=frozenset({(7, "some_tool")}))
    gk = _gatekeeper(monkeypatch, [handle], grant=exact)
    assert await gk.list_visible_resources(_PRINCIPAL) == ([], [])
    assert await gk.list_visible_prompts(_PRINCIPAL) == []

    classed = Grant(
        agent_id=5,
        agent_name="agent",
        allowed=frozenset(),
        allowed_classes=frozenset({(7, "read")}),
    )
    gk = _gatekeeper(monkeypatch, [handle], grant=classed)
    assert await gk.list_visible_resources(_PRINCIPAL) == ([], [])
    assert await gk.list_visible_prompts(_PRINCIPAL) == []


async def test_visibility_capability_gates_per_primitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = _prim_handle(
        capabilities="resources-only",
        resources=[_resource("file:///a")],
        prompts=[_prompt("p")],
    )
    gk = _gatekeeper(monkeypatch, [handle], grant=_grant_for())
    resources, _templates = await gk.list_visible_resources(_PRINCIPAL)
    assert [r.uri for r in resources] == ["gw.ws.alpha+file:///a"]
    assert await gk.list_visible_prompts(_PRINCIPAL) == []

    unknown = _prim_handle(capabilities="none", resources=[_resource("file:///a")])
    gk = _gatekeeper(monkeypatch, [unknown], grant=_grant_for())
    assert await gk.list_visible_resources(_PRINCIPAL) == ([], [])


async def test_visibility_workspace_search_and_unknown_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreign = _prim_handle(
        workspace_id=2,
        resources=[_resource("file:///a")],
        prompts=[_prompt("p")],
    )
    gk = _gatekeeper(monkeypatch, [foreign], grant=_grant_for())
    assert await gk.list_visible_resources(_PRINCIPAL) == ([], [])
    assert await gk.list_visible_prompts(_PRINCIPAL) == []
    assert await gk.list_visible_resources(None) == ([], [])
    assert await gk.list_visible_prompts(None) == []

    search_agent = SimpleNamespace(
        id=5, name="agent", workspace_id=1, policies=[], tool_exposure_mode="search"
    )
    local = _prim_handle(resources=[_resource("file:///a")], prompts=[_prompt("p")])
    gk = _gatekeeper(monkeypatch, [local], grant=_grant_for(), agent_row=search_agent)
    assert await gk.list_visible_resources(_PRINCIPAL) == ([], [])
    assert await gk.list_visible_prompts(_PRINCIPAL) == []

    gk = _gatekeeper(monkeypatch, [local], grant=_grant_for(), agent_row=None)
    assert await gk.list_visible_resources(_PRINCIPAL) == ([], [])


def test_resolve_resource_owner_coded_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    handle = _prim_handle()
    gk = _gatekeeper(monkeypatch, [handle], grant=_grant_for())

    resolved, original = gk.resolve_resource_owner(_PRINCIPAL, "gw.ws.alpha+git+ssh://h/r")
    assert resolved is handle
    assert original == "git+ssh://h/r"

    with pytest.raises(InvalidResourceUriError) as malformed:
        gk.resolve_resource_owner(_PRINCIPAL, "file:///x")
    assert malformed.value.reason == "malformed"

    with pytest.raises(InvalidResourceUriError) as unknown:
        gk.resolve_resource_owner(_PRINCIPAL, "gw.ws.ghost+file:///x")
    assert unknown.value.reason == "unknown_handle"


def test_resolve_owner_workspace_mismatch_and_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreign = _prim_handle(workspace_id=2)
    gk = _gatekeeper(monkeypatch, [foreign], grant=_grant_for())
    with pytest.raises(InvalidResourceUriError) as mismatch:
        gk.resolve_resource_owner(_PRINCIPAL, "gw.ws.alpha+file:///x")
    assert mismatch.value.reason == "workspace_mismatch"
    with pytest.raises(InvalidPromptNameError) as prompt_mismatch:
        gk.resolve_prompt_owner(_PRINCIPAL, "ws__alpha__greet")
    assert prompt_mismatch.value.reason == "workspace_mismatch"

    local = _prim_handle()
    gk = _gatekeeper(monkeypatch, [local], grant=_grant_for())
    resolved, native = gk.resolve_prompt_owner(_PRINCIPAL, "ws__alpha__a__b")
    assert resolved is local
    assert native == "a__b"
    with pytest.raises(InvalidPromptNameError) as malformed:
        gk.resolve_prompt_owner(_PRINCIPAL, "greet")
    assert malformed.value.reason == "malformed"
    with pytest.raises(InvalidPromptNameError) as unknown:
        gk.resolve_prompt_owner(_PRINCIPAL, "ws__ghost__greet")
    assert unknown.value.reason == "unknown_handle"


# -- cursor substrate ---------------------------------------------------------------


def test_resources_cursor_walk_and_domain_separation() -> None:
    resources = sorted(
        [_resource(f"gw.ws.alpha+file:///{c}") for c in "abcde"],
        key=lambda r: r.uri,
    )
    codec = resources_cursor_codec(b"shared-key")
    page1, cursor1 = paginate_resources(resources, None, codec=codec, page_size=2)
    page2, cursor2 = paginate_resources(resources, cursor1, codec=codec, page_size=2)
    page3, cursor3 = paginate_resources(resources, cursor2, codec=codec, page_size=2)
    assert [len(p) for p in (page1, page2, page3)] == [2, 2, 1]
    assert cursor1 is not None and cursor2 is not None and cursor3 is None

    # Same explicit key, different primitive domain: cursors never cross.
    with pytest.raises(InvalidCursorError):
        paginate_prompts([_prompt("x")], cursor1, codec=prompts_cursor_codec(b"shared-key"))
    with pytest.raises(InvalidCursorError):
        paginate_resources(
            resources, cursor1, codec=prompts_cursor_codec(b"shared-key"), page_size=2
        )


def test_prompts_cursor_walk_and_domain_separation() -> None:
    prompts = [_prompt(f"ws__alpha__p{i}") for i in range(3)]
    codec = prompts_cursor_codec(b"shared-key")
    page1, cursor = paginate_prompts(prompts, None, codec=codec, page_size=2)
    page2, cursor2 = paginate_prompts(prompts, cursor, codec=codec, page_size=2)
    assert (len(page1), len(page2), cursor2) == (2, 1, None)
    with pytest.raises(InvalidCursorError):
        paginate_tools(
            [types.Tool(name="ws__alpha__t", input_schema={"type": "object"})],
            cursor,
            codec=tools_cursor_codec(b"shared-key"),
        )


def test_cursor_fingerprint_binds_key_set_but_not_definitions() -> None:
    codec = resources_cursor_codec(b"k")
    v1 = [_resource("gw.ws.alpha+file:///a"), _resource("gw.ws.alpha+file:///b")]
    _page, cursor = paginate_resources(v1, None, codec=codec, page_size=1)

    # Key set changed mid-walk: coded failure, never a silent skip/dup.
    changed_set = v1 + [_resource("gw.ws.alpha+file:///c")]
    with pytest.raises(InvalidCursorError):
        paginate_resources(changed_set, cursor, codec=codec, page_size=1)

    # Definition-only change (same URIs): walk continues (T27a precedent).
    changed_defs = [
        _resource("gw.ws.alpha+file:///a", name="renamed-a"),
        _resource("gw.ws.alpha+file:///b", name="renamed-b"),
    ]
    page2, _ = paginate_resources(changed_defs, cursor, codec=codec, page_size=1)
    assert [r.uri for r in page2] == ["gw.ws.alpha+file:///b"]


def test_legacy_tools_cursor_without_domain_still_decodes() -> None:
    import base64
    import json

    codec = tools_cursor_codec(b"legacy-key")
    payload = json.dumps(
        {"v": 1, "after": "ws__alpha__a", "fp": "fp1"}, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    legacy = f"{payload_b64}.{codec._sign(payload_b64)}"  # noqa: SLF001 - pin legacy shape
    assert codec.decode(legacy, fingerprint="fp1") == "ws__alpha__a"
    # ...but a domain-less token never validates for another primitive.
    with pytest.raises(InvalidCursorError):
        resources_cursor_codec(b"legacy-key").decode(legacy, fingerprint="fp1")


def test_tools_cursor_codec_unchanged_shape() -> None:
    codec = CursorCodec(b"unit-key")
    cursor = codec.encode(after="ws__alpha__a", fingerprint="fp")
    assert CursorCodec(b"unit-key").decode(cursor, fingerprint="fp") == "ws__alpha__a"
    assert tools_cursor_codec(b"unit-key").decode(cursor, fingerprint="fp") == "ws__alpha__a"


# -- edge handlers: resources land in T30b; prompts stay absent until T31 --------


def test_agent_edge_resource_handlers_registered_prompts_registered() -> None:
    class _Manager:
        def connected_handles(self) -> list[Any]:
            return []

    server = GatewayServer(
        _Manager(),  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        settings=ProxySettings(),
        cursor_key=b"test-cursor-key",
    )
    for method in (
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "resources/subscribe",
        "resources/unsubscribe",
    ):
        assert server.server.get_request_handler(method) is not None, method
    for method in (
        "prompts/list",
        "prompts/get",
    ):
        assert server.server.get_request_handler(method) is not None, method
    assert server.server.get_request_handler("tools/list") is not None

    modern_caps = server.server.get_capabilities(protocol_version="2026-07-28")
    assert modern_caps.resources is not None
    # Honest modern advertisement (T30b): list_changed is delivered on
    # listen streams, subscribe (resourceSubscriptions) is not served.
    assert modern_caps.resources.list_changed is True
    assert modern_caps.resources.subscribe is False
    # Prompts served since T31; detailed honesty asserts live in
    # test_prompts_serving.py.
    assert modern_caps.prompts is not None
    assert modern_caps.prompts.list_changed is True
    legacy_caps = server.server.create_initialization_options().capabilities
    assert legacy_caps.resources is not None
    assert legacy_caps.resources.list_changed is True
    assert legacy_caps.resources.subscribe is True
    assert legacy_caps.prompts is not None
    assert legacy_caps.prompts.list_changed is True
