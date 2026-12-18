"""Ratchet for the ad-hoc `{ws}__{mcp}__{tool}` namespace encoder sites.

`EXPECTED_SITES` is a freeze, not a target: consolidating the codec into
`mcps/primitives.py` must shrink it, and any addition is a regression. The
behavioral cases characterize `main` @ 6de5d13; the one marked **KNOWN GAP**
pins the owner-hint copy in `app_factory.py`, which parses without the slug
validation the gatekeeper applies.
"""

from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.types import Tool

import mcp_gateway.api.agents as agents_module
from mcp_gateway.api.agents import agent_tools_preview
from mcp_gateway.app_factory import make_owner_hint
from mcp_gateway.proxy.gatekeeper import _gateway_tool_name, _parse_tool_name

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"
SEPARATOR = "__"

EXPECTED_SITES = {
    "api/agents.py": {"agent_tools_preview"},
    "app_factory.py": {"_mcp_id_for_tool"},
    "mcps/filtering.py": {"_invalid_tool_name_reason"},
    "mcps/primitives.py": {"namespace_prompt_name", "parse_namespaced_prompt_name"},
    "proxy/gatekeeper.py": {"_gateway_tool_name", "_parse_tool_name"},
}


def _own_body_nodes(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    """Nodes from a function body, without descending into nested functions/lambdas."""
    collected: list[ast.AST] = []
    stack: list[ast.AST] = list(node.body)
    while stack:
        current = stack.pop()
        collected.append(current)
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(current))
    return collected


def scan_encoding_sites() -> dict[str, set[str]]:
    sites: dict[str, set[str]] = {}
    for path in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(SRC_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            has_separator = any(
                isinstance(child, ast.Constant) and child.value == SEPARATOR
                for child in _own_body_nodes(node)
            )
            if has_separator:
                sites.setdefault(relative, set()).add(node.name)
    return sites


class _FakeResult:
    def all(self) -> list[Any]:
        return []


class _FakeDb:
    async def execute(self, *args: Any, **kwargs: Any) -> _FakeResult:
        return _FakeResult()


@asynccontextmanager
async def _fake_session() -> Any:
    yield _FakeDb()


class _FakeFactory:
    def __call__(self) -> Any:
        return _fake_session()


class _FakeManager:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def handle_by_namespace(self, ws_slug: str, mcp_slug: str) -> None:
        self.calls.append((ws_slug, mcp_slug))
        return None


def test_namespace_encoding_sites_are_frozen() -> None:
    assert scan_encoding_sites() == EXPECTED_SITES


@pytest.mark.asyncio
async def test_owner_hint_accepts_prefix_the_gatekeeper_rejects() -> None:
    # KNOWN GAP: app_factory splits without the slug validation the gatekeeper applies.
    manager = _FakeManager()
    hint = await make_owner_hint(manager, _FakeFactory())(1, "WS__mcp__tool")
    assert _parse_tool_name("WS__mcp__tool") is None
    assert manager.calls == [("WS", "mcp")]
    assert hint is None


@pytest.mark.asyncio
async def test_owner_hint_uses_the_first_two_separators() -> None:
    manager = _FakeManager()
    await make_owner_hint(manager, _FakeFactory())(1, "ws__mcp__a__b")
    parsed = _parse_tool_name("ws__mcp__a__b")
    assert parsed is not None
    assert manager.calls == [(parsed[0], parsed[1])]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ws__mcp", "tool_only", ""])
async def test_owner_hint_ignores_names_without_three_parts(name: str) -> None:
    manager = _FakeManager()
    hint = await make_owner_hint(manager, _FakeFactory())(1, name)
    assert manager.calls == []
    assert hint is None


@pytest.mark.asyncio
async def test_agent_preview_names_tools_like_the_gatekeeper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle = SimpleNamespace(
        ws_slug="ws",
        slug="mcp",
        tools=[Tool(name="do__thing", input_schema={})],
        mcp=SimpleNamespace(id=5, name="MCP", workspace_id=1),
    )

    class _Manager:
        def connected_handles(self) -> list[Any]:
            return [handle]

    grant = SimpleNamespace(allows=lambda *args: True)

    async def _fake_load_agent(db: Any, agent_id: int) -> Any:
        return SimpleNamespace(workspace_id=1)

    async def _fake_resolve_grant(db: Any, agent: Any) -> Any:
        return grant

    monkeypatch.setattr(agents_module, "load_agent", _fake_load_agent)
    monkeypatch.setattr(agents_module, "resolve_grant", _fake_resolve_grant)
    monkeypatch.setattr(agents_module, "get_manager", lambda request: _Manager())

    preview = await agent_tools_preview(1, object(), None)
    assert preview[0].tools == [_gateway_tool_name("ws", "mcp", "do__thing")]
