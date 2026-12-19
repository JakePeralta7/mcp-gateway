"""Stage order and short-circuits of ``Gatekeeper.call_tool`` policy stages.

Every assertion here characterizes mcp-gateway ``main`` behavior as it is
today: the recorded collaborator sequence is the contract a future
``ToolCallPolicy`` pipeline (OOP-15 F5) must preserve. A reorder is only
acceptable as a deliberate golden update in the same commit that changes
the order.

Stages under test (source order): parse/ownership -> handle/workspace ->
native tool -> agent -> grant -> RBAC -> IP -> quota -> HITL scan ->
approval creation.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest
from mcp.types import CallToolResult, TextContent

from mcp_gateway.proxy import gatekeeper as gatekeeper_module
from mcp_gateway.proxy.gatekeeper import Gatekeeper, ToolCallOutcome
from mcp_gateway.proxy.hitl_approvals import HitlApprovalService
from mcp_gateway.proxy.rbac import AgentPrincipal
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.security.rate_limit import RateLimitDecision

_PRINCIPAL = AgentPrincipal(agent_id=5, agent_name="agent", workspace_id=1)
_TOOL_NAME = "ws__github__echo"
_UNSET = object()

#: Every policy stage that runs before serving for an allowed, cacheable
#: call: handle lookup, DB session, agent, grant, RBAC, IP, quota, HITL scan.
_POLICY_PREFIX = [
    "handle",
    "db_enter",
    "agent",
    "grant",
    "allows",
    "audit_ip",
    "check_ip",
    "quota",
    "requires_hitl",
]


class _Recorder(list[str]):
    def add(self, label: str) -> None:
        self.append(label)


class _FakeSessionCtx:
    def __init__(self, rec: _Recorder) -> None:
        self._rec = rec

    async def __aenter__(self) -> object:
        self._rec.add("db_enter")
        return object()

    async def __aexit__(self, *exc: object) -> None:
        self._rec.add("db_exit")


class _FakeFactory:
    def __init__(self, rec: _Recorder) -> None:
        self._rec = rec

    def __call__(self) -> _FakeSessionCtx:
        return _FakeSessionCtx(self._rec)


class _FakeGrant:
    def __init__(
        self,
        rec: _Recorder,
        *,
        allows: bool = True,
        ip_ok: bool = True,
        hitl: bool = False,
    ) -> None:
        self._rec = rec
        self._allows = allows
        self._ip_ok = ip_ok
        self._hitl = hitl
        self.policy_version = "v1"

    def allows(self, mcp_id: int, tool_name: str, tool_class: str | None = None) -> bool:
        self._rec.add("allows")
        return self._allows

    def check_ip(self, agent_ip: str | None) -> bool:
        self._rec.add("check_ip")
        return self._ip_ok

    def requires_hitl(self, mcp_id: int, tool_name: str, tool_class: str | None = None) -> bool:
        self._rec.add("requires_hitl")
        return self._hitl


class _FakeManager:
    def __init__(self, rec: _Recorder, handle: Any) -> None:
        self._rec = rec
        self._handle = handle
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.result = CallToolResult(content=[TextContent(type="text", text="ok")], is_error=False)

    def handle_by_namespace(self, ws_slug: str, mcp_slug: str) -> Any:
        self._rec.add("handle")
        return self._handle

    async def call_tool(self, handle: Any, name: str, arguments: dict[str, Any]) -> CallToolResult:
        self._rec.add("call_tool")
        self.calls.append(dict(arguments))
        if self.error is not None:
            raise self.error
        return self.result


class _FakeCache:
    def __init__(self, rec: _Recorder, cached: CallToolResult | None = None) -> None:
        self._rec = rec
        self.cached = cached
        self.stored: list[CallToolResult] = []
        self.scopes: list[int | None] = []

    async def get(self, key: Any, *, scope: int | None = None) -> CallToolResult | None:
        self._rec.add("cache_get")
        self.scopes.append(scope)
        return self.cached

    async def set(self, key: Any, value: CallToolResult, *, scope: int | None = None) -> None:
        self._rec.add("cache_set")
        self.scopes.append(scope)
        self.stored.append(value)


class _FakeHitl:
    def __init__(self, rec: _Recorder, outcome: ToolCallOutcome | None = None) -> None:
        self._rec = rec
        self.outcome = outcome
        self.created: dict[str, Any] | None = None

    def resolve_target(
        self, agent: Any, mcp_id: int, tool_name: str, tool_class: str | None
    ) -> Any:
        return HitlApprovalService.resolve_target(agent, mcp_id, tool_name, tool_class)

    def strip_confirm(self, arguments: dict[str, Any]) -> dict[str, Any] | None:
        return HitlApprovalService.strip_confirm(arguments)

    async def create_approval(self, **kwargs: Any) -> int:
        self._rec.add("create_approval")
        self.created = kwargs
        return 99

    async def wait_for_approval(self, ctx: Any, **kwargs: Any) -> ToolCallOutcome:
        self._rec.add("wait_approval")
        assert ctx is not None
        assert self.outcome is not None
        return self.outcome


def _tool(name: str = "echo", **hints: bool) -> types.Tool:
    kwargs: dict[str, Any] = {}
    if hints:
        kwargs["annotations"] = types.ToolAnnotations(**hints)  # type: ignore[arg-type]
    return types.Tool(name=name, description=name, input_schema={"type": "object"}, **kwargs)


def _webhook_agent() -> SimpleNamespace:
    permission = SimpleNamespace(mcp_id=7, tool_name=None, tool_class=None, requires_hitl=True)
    policy = SimpleNamespace(
        id=11,
        name="pol",
        workspace_id=1,
        hitl_webhook_url="https://approver.example/hook",
        permissions=[permission],
    )
    return SimpleNamespace(id=5, name="agent", workspace_id=1, policies=[policy])


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tool: types.Tool | None = None,
    handle: Any = _UNSET,
    handle_kwargs: dict[str, Any] | None = None,
    agent: Any = _UNSET,
    grant_kwargs: dict[str, Any] | None = None,
    quota: RateLimitDecision | None = None,
    cached: CallToolResult | None = None,
    hitl_outcome: ToolCallOutcome | None = None,
    cache_ttl: float = 30.0,
) -> tuple[Gatekeeper, _FakeManager, _Recorder]:
    rec = _Recorder()
    tool = tool if tool is not None else _tool("echo", readOnlyHint=True)
    if handle is _UNSET:
        handle = SimpleNamespace(
            mcp=SimpleNamespace(id=7, workspace_id=1, name="GitHub"),
            tools=[tool],
            connected=True,
            slug="github",
            ws_slug="ws",
        )
    for key, value in (handle_kwargs or {}).items():
        setattr(handle, key, value)
    if agent is _UNSET:
        agent = SimpleNamespace(id=5, name="agent", workspace_id=1, policies=[])
    grant = _FakeGrant(rec, **(grant_kwargs or {}))
    manager = _FakeManager(rec, handle)

    async def _get_agent(db: Any, agent_id: int) -> Any:
        rec.add("agent")
        return agent

    async def _resolve_grant(db: Any, agent_row: Any, reader: Any = None) -> Any:
        rec.add("grant")
        return grant

    def _audit_context() -> Any:
        rec.add("audit_ip")
        return SimpleNamespace(ip="10.0.0.1")

    monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _get_agent)
    monkeypatch.setattr(gatekeeper_module, "resolve_grant", _resolve_grant)
    monkeypatch.setattr(gatekeeper_module, "current_audit_context", _audit_context)

    gk = Gatekeeper(
        manager,  # type: ignore[arg-type]
        _FakeFactory(rec),  # type: ignore[arg-type]
        _FakeCache(rec, cached),  # type: ignore[arg-type]
        settings=ProxySettings(cache_ttl_seconds=cache_ttl, agent_tool_calls_per_minute=0),
    )

    async def _quota(agent_id: int) -> RateLimitDecision | None:
        rec.add("quota")
        return quota

    gk._check_agent_quota = _quota  # type: ignore[method-assign]
    gk.hitl_approvals = _FakeHitl(rec, hitl_outcome)  # type: ignore[assignment]
    return gk, manager, rec


async def test_unknown_tool_name_opens_no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, manager, rec = _setup(monkeypatch)
    outcome = await gk.call_tool(_PRINCIPAL, "not-a-namespaced-name", {})
    assert outcome.status == "denied"
    assert outcome.reason == "unknown_tool"
    assert list(rec) == []
    assert manager.calls == []


async def test_missing_handle_stops_before_session(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, _manager, rec = _setup(monkeypatch, handle=None)
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "unknown_tool"
    assert list(rec) == ["handle"]


async def test_workspace_mismatch_stops_before_session(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, _manager, rec = _setup(
        monkeypatch,
        handle_kwargs={"mcp": SimpleNamespace(id=7, workspace_id=2, name="GitHub")},
    )
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "unknown_tool"
    assert list(rec) == ["handle"]


async def test_unknown_native_tool_stops_before_session(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, _manager, rec = _setup(monkeypatch, handle_kwargs={"tools": []})
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "unknown_tool"
    assert list(rec) == ["handle"]


async def test_missing_agent_stops_before_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, _manager, rec = _setup(monkeypatch, agent=None)
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "unauthenticated"
    # The handle lookup precedes the DB session; the brief's sketch omitted it.
    assert list(rec) == ["handle", "db_enter", "agent", "db_exit"]


async def test_rbac_denial_never_reads_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, _manager, rec = _setup(monkeypatch, grant_kwargs={"allows": False})
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "no_permission"
    assert list(rec) == ["handle", "db_enter", "agent", "grant", "allows", "db_exit"]


async def test_ip_denial_stops_before_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    gk, _manager, rec = _setup(monkeypatch, grant_kwargs={"ip_ok": False})
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "ip_restricted"
    assert list(rec) == [
        "handle",
        "db_enter",
        "agent",
        "grant",
        "allows",
        "audit_ip",
        "check_ip",
        "db_exit",
    ]


async def test_quota_denial_stops_before_hitl(monkeypatch: pytest.MonkeyPatch) -> None:
    quota = RateLimitDecision(allowed=False, count=11, limit=10, retry_after_seconds=5)
    gk, _manager, rec = _setup(monkeypatch, quota=quota)
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "quota_exceeded"
    assert list(rec) == [
        "handle",
        "db_enter",
        "agent",
        "grant",
        "allows",
        "audit_ip",
        "check_ip",
        "quota",
        "db_exit",
    ]


async def test_hitl_confirm_fallback_strips_confirm_and_bypasses_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gk, manager, rec = _setup(monkeypatch, grant_kwargs={"hitl": True})
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {"confirm": True, "path": "x"})
    assert outcome.status == "ok"
    assert outcome.hitl_confirm_fallback is True
    assert manager.calls == [{"path": "x"}]
    assert list(rec) == [*_POLICY_PREFIX, "db_exit", "call_tool"]
    assert "cache_get" not in rec
    assert "cache_set" not in rec


async def test_hitl_without_webhook_and_without_confirm_denies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gk, manager, rec = _setup(monkeypatch, grant_kwargs={"hitl": True})
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "denied"
    assert outcome.reason == "hitl_confirm_required"
    assert list(rec) == [*_POLICY_PREFIX, "db_exit"]
    assert manager.calls == []


async def test_hitl_webhook_waits_after_session_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    hitl_outcome = ToolCallOutcome(
        CallToolResult(content=[TextContent(type="text", text="hitl-ok")]), "ok", 7, "echo"
    )
    gk, manager, rec = _setup(
        monkeypatch,
        agent=_webhook_agent(),
        grant_kwargs={"hitl": True},
        hitl_outcome=hitl_outcome,
    )
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome is hitl_outcome
    assert list(rec) == [*_POLICY_PREFIX, "create_approval", "db_exit", "wait_approval"]
    assert manager.calls == []


async def test_hitl_wait_precedes_connected_check(monkeypatch: pytest.MonkeyPatch) -> None:
    hitl_outcome = ToolCallOutcome(
        CallToolResult(content=[TextContent(type="text", text="hitl-ok")]), "ok", 7, "echo"
    )
    gk, manager, rec = _setup(
        monkeypatch,
        agent=_webhook_agent(),
        handle_kwargs={"connected": False},
        grant_kwargs={"hitl": True},
        hitl_outcome=hitl_outcome,
    )
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    # The approval wait still runs: connectedness is checked only after it.
    assert outcome is hitl_outcome
    assert list(rec) == [*_POLICY_PREFIX, "create_approval", "db_exit", "wait_approval"]
    assert manager.calls == []


async def test_disconnected_handle_is_unavailable_after_policy_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gk, manager, rec = _setup(monkeypatch, handle_kwargs={"connected": False})
    outcome = await gk.call_tool(_PRINCIPAL, _TOOL_NAME, {})
    assert outcome.status == "unavailable"
    assert outcome.reason == "mcp_unavailable"
    assert list(rec) == [*_POLICY_PREFIX, "db_exit"]
    assert manager.calls == []
