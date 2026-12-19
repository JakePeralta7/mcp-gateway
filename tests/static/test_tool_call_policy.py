"""Per-stage unit tests for the ``ToolCallPolicy`` pipeline (OOP-15 F5).

``ToolCallPolicy`` owns the policy half of ``Gatekeeper.call_tool``:
parse/ownership -> handle/workspace -> native tool -> agent -> grant ->
RBAC -> IP -> quota -> HITL scan/approval. These tests exercise each stage
directly so a stage regression names the stage, while
``test_call_tool_policy_order.py`` keeps pinning the composed order.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest

from mcp_gateway.mcps.primitives import parse_namespaced_tool_name
from mcp_gateway.proxy import gatekeeper as gatekeeper_module
from mcp_gateway.proxy.gatekeeper import (
    Gatekeeper,
    ToolCallOutcome,
    ToolCallPlan,
    ToolCallPolicy,
    _CallTarget,
)
from mcp_gateway.proxy.hitl_approvals import HitlApprovalService
from mcp_gateway.proxy.rbac import AgentPrincipal
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.security.rate_limit import RateLimitDecision

_PRINCIPAL = AgentPrincipal(agent_id=5, agent_name="agent", workspace_id=1)
_TOOL_NAME = "ws__github__echo"


class _SessionCtx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Factory:
    def __call__(self) -> _SessionCtx:
        return _SessionCtx()


class _Grant:
    def __init__(self, *, allows: bool = True, ip_ok: bool = True, hitl: bool = False) -> None:
        self.policy_version = "v7"
        self._allows = allows
        self._ip_ok = ip_ok
        self._hitl = hitl

    def allows(self, mcp_id: int, tool_name: str, tool_class: str | None = None) -> bool:
        return self._allows

    def check_ip(self, agent_ip: str | None) -> bool:
        return self._ip_ok

    def requires_hitl(self, mcp_id: int, tool_name: str, tool_class: str | None = None) -> bool:
        return self._hitl


class _Manager:
    def __init__(self, handle: Any) -> None:
        self._handle = handle

    def handle_by_namespace(self, ws_slug: str, mcp_slug: str) -> Any:
        return self._handle


class _Hitl:
    def __init__(self, target: Any = None) -> None:
        self.target = target
        self.created: dict[str, Any] | None = None

    def resolve_target(
        self, agent: Any, mcp_id: int, tool_name: str, tool_class: str | None
    ) -> Any:
        return self.target

    def strip_confirm(self, arguments: dict[str, Any]) -> dict[str, Any] | None:
        return HitlApprovalService.strip_confirm(arguments)

    async def create_approval(self, **kwargs: Any) -> int:
        self.created = kwargs
        return 99


def _tool(name: str = "echo", **hints: bool) -> types.Tool:
    kwargs: dict[str, Any] = {}
    if hints:
        kwargs["annotations"] = types.ToolAnnotations(**hints)  # type: ignore[arg-type]
    return types.Tool(name=name, description=name, input_schema={"type": "object"}, **kwargs)


def _handle(*, workspace_id: int = 1, tools: list[types.Tool] | None = None) -> Any:
    return SimpleNamespace(
        mcp=SimpleNamespace(id=7, workspace_id=workspace_id, name="GitHub"),
        tools=tools if tools is not None else [_tool("echo", readOnlyHint=True)],
        connected=True,
        slug="github",
        ws_slug="ws",
    )


def _policy(
    monkeypatch: pytest.MonkeyPatch,
    *,
    handle: Any = None,
    agent: Any = None,
    grant: _Grant | None = None,
    quota: RateLimitDecision | None = None,
    hitl_target: Any = None,
) -> tuple[ToolCallPolicy, _Hitl]:
    handle = _handle() if handle is None else handle
    agent = (
        SimpleNamespace(id=5, name="agent", workspace_id=1, policies=[]) if agent is None else agent
    )
    grant = _Grant() if grant is None else grant
    hitl = _Hitl(hitl_target)

    async def _get_agent(db: Any, agent_id: int) -> Any:
        return agent

    async def _resolve_grant(db: Any, agent_row: Any, reader: Any = None) -> Any:
        return grant

    monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _get_agent)
    monkeypatch.setattr(gatekeeper_module, "resolve_grant", _resolve_grant)
    monkeypatch.setattr(
        gatekeeper_module, "current_audit_context", lambda: SimpleNamespace(ip="10.0.0.1")
    )
    gk = Gatekeeper(
        _Manager(handle),  # type: ignore[arg-type]
        _Factory(),  # type: ignore[arg-type]
        settings=ProxySettings(agent_tool_calls_per_minute=0),
    )

    async def _quota(agent_id: int) -> RateLimitDecision | None:
        return quota

    gk._check_agent_quota = _quota  # type: ignore[method-assign]
    gk.hitl_approvals = hitl  # type: ignore[assignment]
    return ToolCallPolicy(gk), hitl


async def test_resolve_target_returns_namespaced_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch)
    arguments = {"path": "x"}
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, arguments)
    assert isinstance(target, _CallTarget)
    assert target.handle.mcp.id == 7
    assert target.native.name == "echo"
    assert target.name == _TOOL_NAME
    parsed = parse_namespaced_tool_name(target.name)
    assert parsed is not None
    assert (parsed.ws_slug, parsed.mcp_slug, parsed.original_name) == ("ws", "github", "echo")
    assert target.args_hash


async def test_resolve_target_malformed_name_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch)
    outcome = await policy._resolve_target(_PRINCIPAL, "not-namespaced", {})
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason, outcome.mcp_id) == ("denied", "unknown_tool", None)


async def test_resolve_target_workspace_mismatch_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch, handle=_handle(workspace_id=2))
    outcome = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason, outcome.mcp_id) == ("denied", "unknown_tool", None)


async def test_resolve_target_unknown_native_tool_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch, handle=_handle(tools=[]))
    outcome = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason, outcome.mcp_id) == ("denied", "unknown_tool", 7)


async def test_authorize_rbac_denial_precedes_ip_and_quota(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch, grant=_Grant(allows=False))
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(target, _CallTarget)
    outcome = await policy._authorize(object(), target, _PRINCIPAL)
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason) == ("denied", "no_permission")
    assert outcome.policy_version == "v7"


async def test_authorize_ip_denial_precedes_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    quota = RateLimitDecision(allowed=False, count=11, limit=10, retry_after_seconds=5)
    policy, _hitl = _policy(monkeypatch, grant=_Grant(ip_ok=False), quota=quota)
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(target, _CallTarget)
    outcome = await policy._authorize(object(), target, _PRINCIPAL)
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason) == ("denied", "ip_restricted")


async def test_authorize_quota_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    quota = RateLimitDecision(allowed=False, count=11, limit=10, retry_after_seconds=5)
    policy, _hitl = _policy(monkeypatch, quota=quota)
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(target, _CallTarget)
    outcome = await policy._authorize(object(), target, _PRINCIPAL)
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason) == ("denied", "quota_exceeded")
    assert "(10 calls per minute)" in outcome.result.content[0].text


async def test_authorize_success_carries_policy_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch)
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(target, _CallTarget)
    authorized = await policy._authorize(object(), target, _PRINCIPAL)
    assert not isinstance(authorized, ToolCallOutcome)
    assert authorized.ctx.policy_version == "v7"
    assert authorized.ctx.tool_class == "read"
    assert authorized.log_extra["mcp_id"] == 7
    assert authorized.log_extra["tool"] == "echo"


async def test_resolve_hitl_without_hitl_returns_plain_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch)
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {"a": 1})
    assert isinstance(target, _CallTarget)
    authorized = await policy._authorize(object(), target, _PRINCIPAL)
    assert not isinstance(authorized, ToolCallOutcome)
    plan = await policy._resolve_hitl(object(), authorized, _PRINCIPAL, {"a": 1})
    assert isinstance(plan, ToolCallPlan)
    assert plan.hitl_wait is None
    assert plan.hitl_confirm_fallback is False
    assert plan.forward_arguments == {"a": 1}


async def test_resolve_hitl_confirm_fallback_strips_confirm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch, grant=_Grant(hitl=True))
    arguments = {"confirm": True, "path": "x"}
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, arguments)
    assert isinstance(target, _CallTarget)
    authorized = await policy._authorize(object(), target, _PRINCIPAL)
    assert not isinstance(authorized, ToolCallOutcome)
    plan = await policy._resolve_hitl(object(), authorized, _PRINCIPAL, arguments)
    assert isinstance(plan, ToolCallPlan)
    assert plan.hitl_confirm_fallback is True
    assert plan.forward_arguments == {"path": "x"}
    assert plan.hitl_wait is None


async def test_resolve_hitl_without_confirm_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, _hitl = _policy(monkeypatch, grant=_Grant(hitl=True))
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(target, _CallTarget)
    authorized = await policy._authorize(object(), target, _PRINCIPAL)
    assert not isinstance(authorized, ToolCallOutcome)
    outcome = await policy._resolve_hitl(object(), authorized, _PRINCIPAL, {})
    assert isinstance(outcome, ToolCallOutcome)
    assert (outcome.status, outcome.reason) == ("denied", "hitl_confirm_required")


async def test_resolve_hitl_webhook_plans_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    hitl_target = SimpleNamespace(
        webhook_url="https://approver.example/hook", policy_id=11, policy_name="pol"
    )
    policy, hitl = _policy(monkeypatch, grant=_Grant(hitl=True), hitl_target=hitl_target)
    arguments = {"path": "x"}
    target = await policy._resolve_target(_PRINCIPAL, _TOOL_NAME, arguments)
    assert isinstance(target, _CallTarget)
    authorized = await policy._authorize(object(), target, _PRINCIPAL)
    assert not isinstance(authorized, ToolCallOutcome)
    plan = await policy._resolve_hitl(object(), authorized, _PRINCIPAL, arguments)
    assert isinstance(plan, ToolCallPlan)
    wait = plan.hitl_wait
    assert wait is not None
    assert wait.approval_id == 99
    assert wait.arguments == arguments
    assert wait.ctx.tool_class is None
    assert hitl.created is not None
    assert hitl.created["webhook_url"] == "https://approver.example/hook"
    assert hitl.created["policy_id"] == 11


async def test_evaluate_returns_the_typed_union(monkeypatch: pytest.MonkeyPatch) -> None:
    policy, _hitl = _policy(monkeypatch)
    allowed = await policy.evaluate(_PRINCIPAL, _TOOL_NAME, {})
    assert isinstance(allowed, ToolCallPlan)
    denied = await policy.evaluate(_PRINCIPAL, "not-namespaced", {})
    assert isinstance(denied, ToolCallOutcome)
