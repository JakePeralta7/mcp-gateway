"""D5 class-based grants + HITL-when-configured (Task 17).

Service-free unit coverage: annotation classification, the unified
permission matcher, grant resolution, gatekeeper confirm fallback
(via fakes at the manager/DB seams), policies-API validation helpers,
catalog high_privilege flags, and the 0004 migration shape.
"""

from __future__ import annotations

import dataclasses
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import mcp.types as types
import pytest
from fastapi import HTTPException
from mcp.types import CallToolResult, TextContent

from mcp_gateway.api import mcps as mcps_api
from mcp_gateway.api import policies as policies_api
from mcp_gateway.api.schemas.policies import PolicyPermissionIn
from mcp_gateway.mcps.catalog import (
    effective_high_privilege,
    load_catalog,
    shipped_high_privilege_keys,
)
from mcp_gateway.mcps.tool_annotations import classify_tool_class
from mcp_gateway.proxy import gatekeeper as gatekeeper_module
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.gatekeeper import Gatekeeper, ToolCallOutcome
from mcp_gateway.proxy.hitl_approvals import HitlApprovalService
from mcp_gateway.proxy.rbac import (
    AgentPrincipal,
    Grant,
    GrantCache,
    permission_matches,
    resolve_grant,
)
from mcp_gateway.proxy.settings import ProxySettings

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _tool(name: str, **hints: bool | None) -> types.Tool:
    kwargs: dict[str, Any] = {}
    if hints:
        kwargs["annotations"] = types.ToolAnnotations(**hints)  # type: ignore[arg-type]
    return types.Tool(name=name, description=name, input_schema={"type": "object"}, **kwargs)


# -- (a) classification -----------------------------------------------------


def test_classification_table() -> None:
    assert classify_tool_class(_tool("r", readOnlyHint=True)) == "read"
    assert classify_tool_class(_tool("w", readOnlyHint=False)) == "write"
    assert classify_tool_class(_tool("d", destructiveHint=True)) == "destructive"
    # Destructive wins when both hints are set.
    assert classify_tool_class(_tool("x", readOnlyHint=True, destructiveHint=True)) == "destructive"
    assert classify_tool_class(_tool("x2", readOnlyHint=True, destructiveHint=False)) == "read"
    # Missing annotation object / hints default to write, never read.
    assert classify_tool_class(_tool("bare")) == "write"
    assert classify_tool_class(_tool("none-hints", readOnlyHint=None)) == "write"  # type: ignore[arg-type]
    assert classify_tool_class(None) == "write"
    assert classify_tool_class(object()) == "write"


# -- (b) matching -----------------------------------------------------------


def _perm(
    mcp_id: int = 7, tool_name: str | None = None, tool_class: str | None = None, hitl: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        mcp_id=mcp_id, tool_name=tool_name, tool_class=tool_class, requires_hitl=hitl
    )


def test_permission_matches_table() -> None:
    # (a) exact name, any tool_class
    assert permission_matches(_perm(tool_name="delete_file"), 7, "delete_file", "destructive")
    assert permission_matches(
        _perm(tool_name="delete_file", tool_class="read"), 7, "delete_file", "destructive"
    )
    assert not permission_matches(_perm(tool_name="delete_file"), 7, "get_file", "read")
    # (b) class grant matches only its class
    assert permission_matches(_perm(tool_class="destructive"), 7, "delete_file", "destructive")
    assert not permission_matches(_perm(tool_class="destructive"), 7, "get_file", "read")
    assert not permission_matches(_perm(tool_class="read"), 7, "delete_file", "destructive")
    assert not permission_matches(_perm(tool_class="read"), 7, "get_file", None)
    # (c) legacy whole-MCP wildcard
    assert permission_matches(_perm(), 7, "anything", "write")
    assert permission_matches(_perm(), 7, "anything", None)
    # (d) legacy '*' hitl entry
    assert permission_matches(_perm(tool_name="*"), 7, "anything", "destructive")
    # other MCP never matches
    assert not permission_matches(_perm(tool_class="read"), 8, "get_file", "read")


def test_grant_class_matching() -> None:
    grant = Grant(
        agent_id=5,
        agent_name="a",
        allowed=frozenset({(7, "exact_tool"), (7, "*")}),
        allowed_classes=frozenset({(7, "destructive")}),
        hitl_classes=frozenset({(7, "destructive")}),
    )
    assert grant.allows(7, "exact_tool")  # exact
    assert grant.allows(7, "anything", "read")  # legacy wildcard
    assert grant.requires_hitl(7, "delete_file", "destructive")
    assert not grant.requires_hitl(7, "get_file", "read")
    class_only = Grant(
        agent_id=5,
        agent_name="a",
        allowed=frozenset(),
        allowed_classes=frozenset({(7, "read")}),
    )
    assert class_only.allows(7, "get_file", "read")
    assert not class_only.allows(7, "delete_file", "destructive")
    assert not class_only.allows(7, "get_file")  # no class supplied: fail closed


async def test_resolve_grant_populates_class_sets() -> None:
    policy = SimpleNamespace(
        id=11,
        workspace_id=1,
        allowed_ips=[],
        permissions=[
            _perm(tool_class="destructive", hitl=True),
            _perm(tool_name="exact_tool"),
            _perm(tool_name=None, tool_class=None),
        ],
    )
    agent = SimpleNamespace(id=5, name="a", workspace_id=1, policies=[policy])
    grant = await resolve_grant(object(), agent, cache=GrantCache())  # type: ignore[arg-type]
    assert (7, "destructive") in grant.allowed_classes
    assert (7, "destructive") in grant.hitl_classes
    assert (7, "exact_tool") in grant.allowed
    assert (7, "*") in grant.allowed
    assert grant.allows(7, "delete_file", "destructive")
    assert grant.requires_hitl(7, "delete_file", "destructive")


# -- gatekeeper fakes -------------------------------------------------------


class _FakeSessionCtx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakeFactory:
    def __call__(self) -> _FakeSessionCtx:
        return _FakeSessionCtx()


class _FakeManager:
    def __init__(self, handle: Any) -> None:
        self._handle = handle
        self.calls: list[dict[str, Any]] = []

    def handle_by_namespace(self, ws_slug: str, mcp_slug: str) -> Any:
        return self._handle

    async def call_tool(self, handle: Any, name: str, arguments: dict[str, Any]) -> CallToolResult:
        self.calls.append(dict(arguments))
        return CallToolResult(content=[TextContent(type="text", text="ok")], is_error=False)


def _gatekeeper_setup(
    monkeypatch: pytest.MonkeyPatch, *, webhook: str | None, cache: TTLCache, tool: types.Tool
):
    perm = _perm(tool_class="destructive", hitl=True)
    policy = SimpleNamespace(
        id=11, name="pol", workspace_id=1, hitl_webhook_url=webhook, permissions=[perm]
    )
    agent = SimpleNamespace(id=5, name="agent", workspace_id=1, policies=[policy])
    grant = Grant(
        agent_id=5,
        agent_name="agent",
        allowed=frozenset(),
        allowed_classes=frozenset({(7, "destructive")}),
        hitl_classes=frozenset({(7, "destructive")}),
        policy_version="v1",
    )
    handle = SimpleNamespace(
        mcp=SimpleNamespace(id=7, workspace_id=1, name="GitHub"),
        tools=[tool],
        connected=True,
        slug="github",
        ws_slug="ws",
    )
    manager = _FakeManager(handle)

    async def _fake_agent(db: Any, agent_id: int) -> Any:
        return agent

    async def _fake_grant(db: Any, agent_row: Any, reader: Any = None) -> Grant:
        return grant

    monkeypatch.setattr(gatekeeper_module, "get_agent_with_grants", _fake_agent)
    monkeypatch.setattr(gatekeeper_module, "resolve_grant", _fake_grant)
    gatekeeper = Gatekeeper(
        manager,  # type: ignore[arg-type]
        _FakeFactory(),  # type: ignore[arg-type]
        cache,
        settings=ProxySettings(cache_ttl_seconds=30.0, agent_tool_calls_per_minute=0),
    )
    return gatekeeper, manager


_PRINCIPAL = AgentPrincipal(agent_id=5, agent_name="agent", workspace_id=1)
_TOOL_NAME = "ws__github__delete_file"


# -- (d) confirm fallback ---------------------------------------------------


async def test_confirm_fallback_proceeds_and_strips(monkeypatch: pytest.MonkeyPatch) -> None:
    tool = _tool("delete_file", destructiveHint=True)
    gatekeeper, manager = _gatekeeper_setup(monkeypatch, webhook=None, cache=TTLCache(), tool=tool)
    outcome = await gatekeeper.call_tool(_PRINCIPAL, _TOOL_NAME, {"confirm": True, "path": "x"})
    assert outcome.status == "ok"
    assert outcome.hitl_confirm_fallback is True
    assert outcome.tool_class == "destructive"
    assert manager.calls == [{"path": "x"}]  # confirm stripped before forwarding


@pytest.mark.parametrize("arguments", [{}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}])
async def test_no_webhook_without_exact_confirm_denies(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any]
) -> None:
    tool = _tool("delete_file", destructiveHint=True)
    gatekeeper, manager = _gatekeeper_setup(monkeypatch, webhook=None, cache=TTLCache(), tool=tool)
    outcome = await gatekeeper.call_tool(_PRINCIPAL, _TOOL_NAME, arguments)
    assert outcome.status == "denied"
    assert outcome.reason == "hitl_confirm_required"
    assert manager.calls == []


async def test_webhook_present_confirm_true_still_hitls_unstripped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _tool("delete_file", destructiveHint=True)
    gatekeeper, manager = _gatekeeper_setup(
        monkeypatch, webhook="https://approver.example/hook", cache=TTLCache(), tool=tool
    )
    seen: dict[str, Any] = {}

    async def _fake_create(self: Any, **kwargs: Any) -> int:
        seen["create_arguments"] = kwargs["arguments"]
        return 99

    async def _fake_wait(self: Any, _ctx: Any, **kwargs: Any) -> ToolCallOutcome:
        seen["wait_arguments"] = kwargs["arguments"]
        return ToolCallOutcome(
            CallToolResult(content=[TextContent(type="text", text="hitl-ok")]),
            "ok",
            7,
            "delete_file",
        )

    monkeypatch.setattr(HitlApprovalService, "create_approval", _fake_create)
    monkeypatch.setattr(HitlApprovalService, "wait_for_approval", _fake_wait)
    outcome = await gatekeeper.call_tool(_PRINCIPAL, _TOOL_NAME, {"confirm": True, "path": "x"})
    assert outcome.status == "ok"
    # Webhook path keeps HITL and does NOT strip confirm (stripping is
    # fallback-only); the approval records the arguments as supplied.
    assert seen["create_arguments"] == {"confirm": True, "path": "x"}
    assert seen["wait_arguments"] == {"confirm": True, "path": "x"}
    assert manager.calls == []


async def test_confirm_fallback_never_served_from_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    # Contradictory hints: destructive classifies destructive, but
    # readOnlyHint makes the tool cacheable under the existing ruling.
    tool = _tool("delete_file", destructiveHint=True, readOnlyHint=True)
    cache = TTLCache()
    gatekeeper, manager = _gatekeeper_setup(monkeypatch, webhook=None, cache=cache, tool=tool)
    arguments = {"confirm": True, "path": "x"}
    key = (5, 7, "delete_file", gatekeeper_module.hash_args(arguments))
    sentinel = CallToolResult(content=[TextContent(type="text", text="sentinel")])
    await cache.set(key, sentinel, scope=1)
    outcome = await gatekeeper.call_tool(_PRINCIPAL, _TOOL_NAME, dict(arguments))
    assert outcome.status == "ok"
    assert outcome.cached is False
    assert manager.calls == [{"path": "x"}]  # executed, not served from cache
    cached = await cache.get(key, scope=1)
    assert cached is not None and cached.content[0].text == "sentinel"  # not overwritten


# -- (e) policy validation --------------------------------------------------


def test_bogus_tool_class_rejected_400() -> None:
    with pytest.raises(HTTPException) as exc:
        policies_api._validate_tool_classes([{"tool_class": "bogus"}])
    assert exc.value.status_code == 400
    policies_api._validate_tool_classes([{"tool_class": "read"}, {"tool_class": None}, {}])


def test_star_with_tool_class_rejected_400() -> None:
    # '*' is the legacy whole-MCP wildcard; combining it with tool_class is
    # ambiguous (matcher/resolver treat '*' as whole-MCP regardless of
    # class) so the policies API rejects the spelling at write time.
    with pytest.raises(HTTPException) as exc:
        policies_api._validate_tool_classes([{"tool_name": "*", "tool_class": "read"}])
    assert exc.value.status_code == 400
    assert "tool_class" in str(exc.value.detail)
    # Legacy '*' alone and NULL+class spellings still validate.
    policies_api._validate_tool_classes([{"tool_name": "*", "tool_class": None}])
    policies_api._validate_tool_classes([{"tool_name": None, "tool_class": "read"}])


async def test_star_with_class_legacy_row_stays_wildcard_in_matcher_and_resolver() -> None:
    # Pre-existing DB rows cannot be created via the API anymore, but if one
    # exists both sites agree: '*' is whole-MCP (case (d)), class ignored.
    legacy = _perm(tool_name="*", tool_class="read")
    assert permission_matches(legacy, 7, "delete_file", "destructive") is True
    policy = SimpleNamespace(id=11, workspace_id=1, allowed_ips=[], permissions=[legacy])
    agent = SimpleNamespace(id=5, name="a", workspace_id=1, policies=[policy])
    grant = await resolve_grant(object(), agent, cache=GrantCache())  # type: ignore[arg-type]
    assert (7, "*") in grant.allowed
    assert (7, "read") not in grant.allowed_classes
    assert grant.allows(7, "delete_file", "destructive")


def test_high_privilege_wildcard_rejected_400() -> None:
    with pytest.raises(HTTPException) as exc:
        policies_api._reject_high_privilege_wildcards(
            [{"mcp_id": 7, "tool_name": None, "tool_class": None}], {7}
        )
    assert exc.value.status_code == 400
    assert "tool_class" in str(exc.value.detail)
    # Class grant and exact grant are fine for high-privilege MCPs.
    policies_api._reject_high_privilege_wildcards(
        [{"mcp_id": 7, "tool_name": None, "tool_class": "destructive"}], {7}
    )
    policies_api._reject_high_privilege_wildcards(
        [{"mcp_id": 7, "tool_name": "delete_file", "tool_class": None}], {7}
    )
    # Non-privilege wildcards still allowed.
    policies_api._reject_high_privilege_wildcards(
        [{"mcp_id": 8, "tool_name": None, "tool_class": None}], {7}
    )


def test_requires_hitl_without_webhook_now_accepted() -> None:
    # The write-time webhook requirement is gone (D5 confirm fallback);
    # requires_hitl rows are writable without a webhook.
    assert not hasattr(policies_api, "_validate_hitl_webhook_requirement")
    perm = PolicyPermissionIn(mcp_id=1, tool_name="echo", requires_hitl=True)
    assert perm.requires_hitl is True


def test_catalog_high_privilege_flags() -> None:
    catalog = load_catalog()
    for key in ("github", "clickhouse", "truenas", "s3"):
        assert catalog[key].high_privilege is True, key
    for key in ("fetch", "everything", "memory"):
        assert catalog[key].high_privilege is False, key


def test_effective_high_privilege_uses_shipped_floor() -> None:
    # Upgraded deployments: migration 0004 left pre-existing rows at the
    # column default (false), so the shipped YAML flag is the floor the
    # write-time guard and the catalog read API both apply.
    assert effective_high_privilege("github", False) is True
    assert effective_high_privilege("github", True) is True
    assert effective_high_privilege("everything", False) is False
    assert effective_high_privilege("unknown-key", False) is False
    assert "github" in shipped_high_privilege_keys()


def test_catalog_read_api_reports_effective_high_privilege() -> None:
    shipped = load_catalog()
    # A pre-0004 (or not-yet-resaved) row stores false for a shipped-high key;
    # the admin catalog read the UI consumes must still report true so its
    # pre-save wildcard warning matches the server's write-time rejection.
    assert (
        mcps_api._catalog_entry_out(
            dataclasses.replace(shipped["github"], high_privilege=False)
        ).high_privilege
        is True
    )
    assert mcps_api._catalog_entry_out(shipped["everything"]).high_privilege is False


# -- (f) migration 0004 shape ------------------------------------------------


class _OpRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        def _record(*args: Any, **kwargs: Any) -> None:
            self.calls.append((name, args, kwargs))

        return _record


def test_migration_0004_expand_and_downgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    path = _REPO_ROOT / "alembic" / "versions" / "0004_tool_class_and_high_privilege.py"
    spec = importlib.util.spec_from_file_location("migration_0004", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0004"
    assert module.down_revision == "0003"

    recorder = _OpRecorder()
    monkeypatch.setattr(module, "op", recorder)
    module.upgrade()
    kinds = [call[0] for call in recorder.calls]
    assert kinds == ["add_column", "create_check_constraint", "add_column"]
    added = [str(call[1]) for call in recorder.calls if call[0] == "add_column"]
    assert any("tool_class" in text for text in added)
    assert any("high_privilege" in text for text in added)

    recorder.calls.clear()
    module.downgrade()
    dropped = [call[0] for call in recorder.calls]
    assert dropped == ["drop_column", "drop_constraint", "drop_column"]
