"""Behavioral goldens for the pure outcome/context helpers in proxy/gatekeeper.py.

The OOP-15 split moves `call_tool` into a policy pipeline; these helpers keep
their contract across that move, so these tests pin their current behavior.
They deliberately do not duplicate the `parse_namespaced_tool_name` malformed
table (tests/static/test_security_unit.py) or the `_cacheable` truth table
(tests/static/test_tool_search.py).
"""

from __future__ import annotations

import dataclasses

import pytest
from mcp.types import CallToolResult, TextContent

from mcp_gateway.mcps.primitives import namespace_tool_name, parse_namespaced_tool_name
from mcp_gateway.proxy.gatekeeper import (
    ToolCallContext,
    ToolCallOutcome,
    _error_result,
)


def _ok_result() -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text="ok")])


def _full_context(*, hitl_confirm_fallback: bool = False) -> ToolCallContext:
    return ToolCallContext(
        mcp_id=7,
        tool="ws__mcp__echo",
        args_hash="deadbeef",
        policy_version="v3",
        tool_class="read",
        hitl_confirm_fallback=hitl_confirm_fallback,
    )


@pytest.mark.parametrize("message", ["", "boom", "multi word: denied"])
def test_error_result_is_one_error_text(message: str) -> None:
    result = _error_result(message)
    assert result.is_error is True
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, TextContent)
    assert block.text == message


@pytest.mark.parametrize(
    ("ws", "mcp", "tool"),
    [("ws", "mcp", "echo"), ("a1", "b-2", "a__b"), ("ws", "mcp", "tool__with__seps")],
)
def test_tool_name_round_trip(ws: str, mcp: str, tool: str) -> None:
    parsed = parse_namespaced_tool_name(namespace_tool_name(ws, mcp, tool))
    assert parsed is not None
    assert (parsed.ws_slug, parsed.mcp_slug, parsed.original_name) == (ws, mcp, tool)


def test_outcome_defaults() -> None:
    result = _error_result("x")
    outcome = ToolCallOutcome(result, "denied", 3, "t")
    assert outcome.result is result
    assert (
        outcome.cached,
        outcome.args_hash,
        outcome.reason,
        outcome.policy_version,
        outcome.tool_class,
        outcome.hitl_confirm_fallback,
    ) == (False, None, None, None, None, False)


def test_denied_carries_context_and_reason() -> None:
    ctx = _full_context(hitl_confirm_fallback=True)
    outcome = ctx.denied("no", reason="rbac")
    assert outcome.status == "denied"
    assert outcome.mcp_id == ctx.mcp_id
    assert outcome.tool == ctx.tool
    assert outcome.args_hash == ctx.args_hash
    assert outcome.policy_version == ctx.policy_version
    assert outcome.tool_class == ctx.tool_class
    assert outcome.hitl_confirm_fallback is True
    assert outcome.cached is False
    assert outcome.reason == "rbac"
    assert outcome.result.is_error is True
    assert outcome.result.content[0].text == "no"


def test_error_carries_context_and_reason() -> None:
    ctx = _full_context(hitl_confirm_fallback=True)
    outcome = ctx.error("boom", reason="downstream")
    assert outcome.status == "error"
    assert outcome.mcp_id == ctx.mcp_id
    assert outcome.tool == ctx.tool
    assert outcome.args_hash == ctx.args_hash
    assert outcome.policy_version == ctx.policy_version
    assert outcome.tool_class == ctx.tool_class
    assert outcome.hitl_confirm_fallback is True
    assert outcome.cached is False
    assert outcome.reason == "downstream"
    assert outcome.result.is_error is True
    assert outcome.result.content[0].text == "boom"


def test_unavailable_forces_reason() -> None:
    ctx = _full_context(hitl_confirm_fallback=True)
    outcome = ctx.unavailable("down")
    assert outcome.status == "unavailable"
    assert outcome.reason == "mcp_unavailable"
    assert outcome.hitl_confirm_fallback is True
    assert outcome.result.is_error is True
    assert outcome.result.content[0].text == "down"


def test_ok_keeps_result_identity_and_cache_flag() -> None:
    ctx = _full_context()
    result = _ok_result()
    outcome = ctx.ok(result)
    assert outcome.result is result
    assert outcome.status == "ok"
    assert outcome.cached is False
    assert outcome.reason is None
    assert ctx.ok(result, cached=True).cached is True


@pytest.mark.parametrize(
    ("context_value", "override", "expected"),
    [(True, None, True), (False, None, False), (True, False, False), (False, True, True)],
)
def test_hitl_override_tristate(context_value: bool, override: bool | None, expected: bool) -> None:
    ctx = _full_context(hitl_confirm_fallback=context_value)
    outcome = ctx.outcome(_ok_result(), "ok", hitl_confirm_fallback=override)
    assert outcome.hitl_confirm_fallback is expected


def test_context_is_frozen() -> None:
    ctx = _full_context()
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.tool = "other"
