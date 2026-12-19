"""Unit goldens for McpConnectionRunner (OOP-13 F1 slice)."""

from __future__ import annotations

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


def _runner() -> tuple[McpConnectionRunner, _Hooks, _Events]:
    hooks, events = _Hooks(), _Events()
    return (
        McpConnectionRunner(
            fire_tools_changed=hooks.tools_changed,
            fire_primitives_changed=hooks.primitives_changed,
            record_security_event=events,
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
