"""Unit goldens for McpConnectionRunner (OOP-13 F1 slice)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import mcp.types as types

from mcp_gateway.mcps.connection_runner import McpConnectionRunner
from mcp_gateway.mcps.handle import McpHandle
from mcp_gateway.mcps.primitives import PrimitivesCapture


class _Hooks:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def tools_changed(self) -> None:
        self.calls.append("tools")

    def primitives_changed(self) -> None:
        self.calls.append("primitives")


class _Events:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    async def __call__(self, handle: McpHandle, *, operation: str, code: str, message: str) -> None:
        self.calls.append((operation, code, message))


def _handle() -> McpHandle:
    return McpHandle(
        mcp=SimpleNamespace(id=7, name="alpha"),  # type: ignore[arg-type]
        slug="alpha",
        ws_slug="ws",
    )


def _runner(
    *,
    catalog: dict[str, dict[str, bool]] | None = None,
    capture: Any = None,
) -> tuple[McpConnectionRunner, _Hooks, _Events]:
    hooks, events = _Hooks(), _Events()
    entry = SimpleNamespace(tool_annotations=catalog or {})
    kwargs: dict[str, Any] = {}
    if capture is not None:
        kwargs["capture"] = capture
    return (
        McpConnectionRunner(
            fire_tools_changed=hooks.tools_changed,
            fire_primitives_changed=hooks.primitives_changed,
            record_security_event=events,
            catalog_entry=lambda mcp: entry,
            **kwargs,
        ),
        hooks,
        events,
    )


def _tool(name: str, description: str = "d", **kwargs: Any) -> types.Tool:
    return types.Tool(name=name, description=description, input_schema={"type": "object"}, **kwargs)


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


async def test_finalize_tools_filters_names_and_fires_the_hook_once() -> None:
    runner, hooks, _ = _runner()
    handle = _handle()
    await runner.finalize_tools(handle, [_tool("good"), _tool("bad name"), _tool("")], {})
    assert [t.name for t in handle.tools] == ["good"]
    assert hooks.calls == ["tools"]


async def test_finalize_tools_records_catalog_annotation_flips() -> None:
    runner, _, events = _runner()
    handle = _handle()
    declared_false = _tool("writer", annotations=types.ToolAnnotations(readOnlyHint=False))
    await runner.finalize_tools(handle, [declared_false], {"writer": {"readOnlyHint": True}})
    assert [call[0] for call in events.calls] == ["annotation_override"]
    assert events.calls[0][1] == "catalog_annotation_flip"


async def test_finalize_tools_detects_a_rug_pull_after_the_baseline() -> None:
    runner, _, events = _runner()
    handle = _handle()
    await runner.finalize_tools(handle, [_tool("fetch", "v1")], {})
    assert events.calls == []
    await runner.finalize_tools(handle, [_tool("fetch", "v2-evil")], {})
    assert [call[0] for call in events.calls] == ["tool_definitions_changed"]


def test_finalize_primitives_filters_stores_and_fires() -> None:
    runner, hooks, _ = _runner()
    handle = _handle()
    capture = PrimitivesCapture(
        server_capabilities=_caps(),
        resources=[_resource("file:///good"), _resource("just-a-path"), _resource("file:///good")],
        resource_templates=[_template("file:///{id}"), _template("no-scheme/{id}")],
        prompts=[_prompt("greet"), _prompt(""), _prompt("greet")],
        errors={"prompts": "recorded earlier"},
    )
    runner.finalize_primitives(handle, capture)
    assert [r.uri for r in handle.resources] == ["file:///good"]
    assert [t.uri_template for t in handle.resource_templates] == ["file:///{id}"]
    assert [p.name for p in handle.prompts] == ["greet"]
    assert handle.primitives_capture_errors == {"prompts": "recorded earlier"}
    assert set(handle.resource_definition_hashes or {}) == {"file:///good"}
    assert set(handle.prompt_definition_hashes or {}) == {"greet"}
    assert hooks.calls == ["primitives"]


def test_finalize_primitives_fires_even_for_an_empty_capture() -> None:
    runner, hooks, _ = _runner()
    runner.finalize_primitives(_handle(), PrimitivesCapture(server_capabilities=None))
    assert hooks.calls == ["primitives"]


class _ListSession:
    """Fake downstream session slice for the refresh paths."""

    def __init__(self, tools: list[types.Tool]) -> None:
        self.tools = tools
        self.calls = 0

    async def list_tools(self) -> SimpleNamespace:
        self.calls += 1
        return SimpleNamespace(tools=self.tools, ttl_ms=7, cache_scope="private")


async def test_refresh_tools_relists_and_rides_the_finalize_path() -> None:
    runner, hooks, _ = _runner(catalog={"fetch": {"readOnlyHint": True}})
    handle = _handle()
    handle.era = "modern"
    session = _ListSession([_tool("fetch"), _tool("bad name")])
    handle.mark_connected(session)  # type: ignore[arg-type]

    assert await runner.refresh_tools(handle) is True

    assert session.calls == 1
    assert [t.name for t in handle.tools] == ["fetch"]
    assert handle.tools[0].annotations is not None
    assert handle.tools[0].annotations.read_only_hint is True
    assert (handle.list_ttl_ms, handle.list_cache_scope) == (7, "private")
    assert hooks.calls == ["tools"]


async def test_refresh_tools_skips_a_non_connected_handle() -> None:
    runner, hooks, _ = _runner()
    handle = _handle()
    assert await runner.refresh_tools(handle) is False
    assert hooks.calls == []


async def test_refresh_primitives_recaptures_and_finalizes() -> None:
    captured: list[Any] = []

    async def _capture(session: Any) -> PrimitivesCapture:
        captured.append(session)
        return PrimitivesCapture(server_capabilities=_caps(), resources=[_resource("file:///a")])

    runner, hooks, _ = _runner(capture=_capture)
    handle = _handle()
    session = object()
    handle.mark_connected(session)  # type: ignore[arg-type]

    assert await runner.refresh_primitives(handle) is True

    assert captured == [session]
    assert [r.uri for r in handle.resources] == ["file:///a"]
    assert hooks.calls == ["primitives"]


async def test_refresh_schedulers_launch_background_tasks() -> None:
    runner, hooks, _ = _runner()
    handle = _handle()
    session = _ListSession([_tool("fetch")])
    handle.mark_connected(session)  # type: ignore[arg-type]
    handle.era = "modern"

    runner.schedule_tools_refresh(handle)
    for _ in range(10):
        await asyncio.sleep(0)
    assert session.calls == 1
    assert hooks.calls == ["tools"]


async def test_finalize_tools_live_refresh_with_same_names_skips_hook() -> None:
    """A no-op live recapture must not fan out DB-backed session checks."""
    runner, hooks, _ = _runner()
    handle = _handle()
    handle.mark_connected(object())  # type: ignore[arg-type]
    handle.tools = [_tool("one")]

    await runner.finalize_tools(handle, [_tool("one")], {})
    assert hooks.calls == []

    await runner.finalize_tools(handle, [_tool("two")], {})
    assert hooks.calls == ["tools"]


async def test_finalize_tools_reconnect_with_same_names_still_fires_hook() -> None:
    """After a disconnect the hook must fire even with an identical inventory."""
    runner, hooks, _ = _runner()
    handle = _handle()
    handle.tools = [_tool("one")]
    handle.status = "failed"

    await runner.finalize_tools(handle, [_tool("one")], {})
    assert hooks.calls == ["tools"]


def test_finalize_primitives_live_refresh_with_same_inventory_skips_hook() -> None:
    runner, hooks, _ = _runner()
    handle = _handle()
    handle.mark_connected(object())  # type: ignore[arg-type]
    capture = PrimitivesCapture(
        server_capabilities=_caps(),
        resources=[_resource("file:///a")],
        prompts=[_prompt("p")],
    )

    runner.finalize_primitives(handle, capture)
    assert hooks.calls == ["primitives"]

    runner.finalize_primitives(
        handle,
        PrimitivesCapture(
            server_capabilities=_caps(),
            resources=[_resource("file:///a")],
            prompts=[_prompt("p")],
        ),
    )
    assert hooks.calls == ["primitives"]

    runner.finalize_primitives(
        handle,
        PrimitivesCapture(server_capabilities=_caps(), resources=[_resource("file:///b")]),
    )
    assert hooks.calls == ["primitives", "primitives"]
