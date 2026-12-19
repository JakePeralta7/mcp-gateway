"""DB-free unit tests for the shared agent service.

No Postgres: statements are compiled, and the operations run against a fake
AsyncSession that records commits, reloads, mutations and side effects.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

import mcp_gateway.api.agent_service as agent_service
from mcp_gateway.api.agent_service import (
    AgentWrite,
    admin_scope,
    agent_list_stmt,
    agent_load_stmt,
    agent_name_clash_stmt,
    agent_out_with_subject,
    check_name_clash,
    create_agent,
    delete_agent,
    ensure_workspace_admin,
    issue_agent_key,
    rotate_agent_key,
    update_agent,
    user_scope,
)
from mcp_gateway.api.services import agent_out
from mcp_gateway.auth.dependencies import AuthenticatedUser
from mcp_gateway.auth.keys import hash_token, key_prefix
from mcp_gateway.db.models import AdminUser, Agent, Policy, User, Workspace, WorkspaceMember


def _workspace(workspace_id: int = 1) -> Workspace:
    return Workspace(id=workspace_id, name=f"ws-{workspace_id}", slug=f"ws-{workspace_id}")


def _agent(
    *,
    agent_id: int = 5,
    owner_user_id: int | None = None,
    oidc_subject: str | None = None,
    workspace_id: int = 1,
) -> Agent:
    agent = Agent(
        id=agent_id,
        name=f"agent-{agent_id}",
        workspace_id=workspace_id,
        guid=f"00000000-0000-0000-0000-{agent_id:012d}",
        api_key_hash="a" * 64,
        key_prefix="mcpk_old",
        key_issued_at=datetime(2026, 1, 1, tzinfo=UTC),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        enabled=True,
        auth_type="api_key",
        owner_user_id=owner_user_id,
        oidc_subject=oidc_subject,
        tool_exposure_mode=None,
    )
    agent.workspace = _workspace(workspace_id)
    agent.policies = []
    agent.owner = None
    return agent


def _write(**overrides: Any) -> AgentWrite:
    values: dict[str, Any] = {"name": "agent", "workspace_id": 1}
    values.update(overrides)
    return AgentWrite(**values)


def _sql(statement: Any) -> str:
    return str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def _where(statement: Any) -> str:
    whereclause = statement.whereclause
    if whereclause is None:
        return ""
    return _sql(whereclause)


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value

    def scalars(self) -> _Result:
        return self

    def all(self) -> Any:
        return self._value or []


class _FakeSession:
    """Minimal AsyncSession stand-in: queued execute results + call counters."""

    def __init__(
        self,
        *,
        results: list[_Result] | None = None,
        workspace: Workspace | None = None,
        membership: WorkspaceMember | None = None,
    ) -> None:
        self.results = list(results or [])
        self.workspace = workspace
        self.membership = membership
        self.executed: list[Any] = []
        self.commits = 0
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.pending: Any = None
        self.next_id = 42

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _Result:
        self.executed.append(statement)
        return self.results.pop(0) if self.results else _Result(None)

    async def commit(self) -> None:
        self.commits += 1
        if self.pending is not None and self.pending.id is None:
            self.pending.id = self.next_id

    async def rollback(self) -> None:
        return None

    async def get(self, model: Any, pk: Any) -> Any:
        if model is Workspace:
            return self.workspace
        if model is WorkspaceMember:
            return self.membership
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        self.pending = obj

    async def delete(self, obj: Any) -> None:
        self.deleted.append(obj)


class _GetOnlySession:
    def __init__(self, membership: WorkspaceMember | None) -> None:
        self.membership = membership
        self.calls = 0

    async def get(self, model: Any, pk: Any) -> Any:
        self.calls += 1
        assert model is WorkspaceMember
        return self.membership


def _admin_auth() -> AuthenticatedUser:
    return AuthenticatedUser(admin=AdminUser(id=1, username="root", password_hash="x"))


def _user_auth(user_id: int = 7) -> AuthenticatedUser:
    return AuthenticatedUser(user=User(id=user_id, username=f"user-{user_id}"))


def _patch_side_effects(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    captured: dict[str, list[Any]] = {"audit": [], "invalidate": [], "notify": []}

    async def fake_record_audit(**kwargs: Any) -> None:
        captured["audit"].append(kwargs)

    async def fake_invalidate(agent_id: int) -> None:
        captured["invalidate"].append(agent_id)

    async def fake_notify(db: Any, agent_ids: Any) -> None:
        captured["notify"].append(list(agent_ids))

    monkeypatch.setattr(agent_service, "record_audit", fake_record_audit)
    monkeypatch.setattr(agent_service, "invalidate_grant_cache", fake_invalidate)
    monkeypatch.setattr(agent_service, "notify_grant_cache_invalidated", fake_notify)
    return captured


# --- statements -----------------------------------------------------------


def test_load_statement_without_owner_has_no_owner_predicate() -> None:
    where = _where(agent_load_stmt(5))
    assert "agents.id = 5" in where
    assert "agents.owner_user_id" not in where


def test_load_statement_with_owner_adds_owner_predicate() -> None:
    sql = _sql(agent_load_stmt(5, owner_user_id=7))
    assert "agents.id = 5" in sql
    assert "agents.owner_user_id = 7" in sql


def test_list_statement_is_workspace_scoped_and_ordered() -> None:
    stmt = agent_list_stmt(3)
    where = _where(stmt)
    assert "agents.workspace_id = 3" in where
    assert "agents.owner_user_id" not in where
    assert "ORDER BY agents.name" in _sql(stmt)


def test_list_statement_with_owner_adds_owner_predicate() -> None:
    sql = _sql(agent_list_stmt(3, owner_user_id=7))
    assert "agents.workspace_id = 3" in sql
    assert "agents.owner_user_id = 7" in sql


def test_name_clash_statement_excludes_given_agent() -> None:
    sql = _sql(agent_name_clash_stmt(3, "taken", exclude_agent_id=9))
    assert "agents.name = 'taken'" in sql
    assert "agents.workspace_id = 3" in sql
    assert "agents.id != 9" in sql


def test_name_clash_statement_without_exclusion_has_no_id_predicate() -> None:
    sql = _sql(agent_name_clash_stmt(3, "taken"))
    assert "agents.id !=" not in sql


# --- mapper ---------------------------------------------------------------


def test_agent_out_with_subject_includes_oidc_subject() -> None:
    agent = _agent(oidc_subject="sub-1")
    out = agent_out_with_subject(agent)
    assert out.oidc_subject == "sub-1"
    base = agent_out(agent)
    assert out.model_dump(exclude={"oidc_subject"}) == base.model_dump(exclude={"oidc_subject"})


# --- key issuance ---------------------------------------------------------


def test_issue_agent_key_sets_hash_prefix_and_issued_at() -> None:
    agent = _agent()
    before = datetime.now(UTC)
    raw = issue_agent_key(agent, "mcpk_")
    assert agent.api_key_hash == hash_token(raw)
    assert agent.key_prefix == key_prefix(raw)
    assert agent.key_issued_at is not None
    assert agent.key_issued_at.tzinfo is not None
    assert agent.key_issued_at >= before


# --- authorization --------------------------------------------------------


async def test_ensure_workspace_admin_superadmin_bypasses_lookup() -> None:
    db = _GetOnlySession(None)
    await ensure_workspace_admin(db, 1, _admin_auth())
    assert db.calls == 0


async def test_ensure_workspace_admin_rejects_non_member() -> None:
    with pytest.raises(HTTPException) as exc:
        await ensure_workspace_admin(_GetOnlySession(None), 1, _user_auth())
    assert exc.value.status_code == 403
    assert exc.value.detail == "insufficient_workspace_role"


async def test_ensure_workspace_admin_rejects_viewer() -> None:
    membership = WorkspaceMember(workspace_id=1, user_id=7, role="member")
    with pytest.raises(HTTPException) as exc:
        await ensure_workspace_admin(_GetOnlySession(membership), 1, _user_auth())
    assert exc.value.status_code == 403
    assert exc.value.detail == "insufficient_workspace_role"


async def test_ensure_workspace_admin_allows_admin_role() -> None:
    membership = WorkspaceMember(workspace_id=1, user_id=7, role="admin")
    await ensure_workspace_admin(_GetOnlySession(membership), 1, _user_auth())


# --- name clash -----------------------------------------------------------


async def test_check_name_clash_raises_conflict_on_hit() -> None:
    db = _FakeSession(results=[_Result(11)])
    with pytest.raises(HTTPException) as exc:
        await check_name_clash(db, 3, "taken")
    assert exc.value.status_code == 409
    assert exc.value.detail == "agent name already exists in workspace"


async def test_check_name_clash_silent_on_miss() -> None:
    await check_name_clash(_FakeSession(results=[_Result(None)]), 3, "free")


async def test_check_name_clash_forwards_exclusion() -> None:
    db = _FakeSession(results=[_Result(None)])
    await check_name_clash(db, 3, "taken", exclude_agent_id=9)
    assert "agents.id != 9" in _sql(db.executed[0])


# --- create ---------------------------------------------------------------


async def test_create_agent_rejects_unknown_workspace() -> None:
    db = _FakeSession(workspace=None)
    with pytest.raises(HTTPException) as exc:
        await create_agent(db, _write(), admin_scope())
    assert exc.value.status_code == 404
    assert exc.value.detail == "workspace not found"


async def test_create_agent_rejects_name_clash(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_side_effects(monkeypatch)
    db = _FakeSession(results=[_Result(3)], workspace=_workspace())
    with pytest.raises(HTTPException) as exc:
        await create_agent(db, _write(name="taken"), admin_scope())
    assert exc.value.status_code == 409


async def test_create_agent_raises_when_reload_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_side_effects(monkeypatch)
    db = _FakeSession(results=[_Result(None), _Result(None)], workspace=_workspace())
    with pytest.raises(RuntimeError, match="agent is missing after reload"):
        await create_agent(db, _write(), admin_scope())


async def test_create_agent_admin_scope_commits_reloads_invalidates_and_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_side_effects(monkeypatch)
    loaded = _agent(agent_id=42, owner_user_id=5, oidc_subject="sub-5")
    db = _FakeSession(results=[_Result(None), _Result(loaded)], workspace=_workspace())
    write = _write(
        name="new-agent",
        tool_exposure_mode="search",
        owner_user_id=5,
        oidc_subject="sub-5",
    )
    out = await create_agent(db, write, admin_scope())

    assert out.api_key
    assert out.oidc_subject == "sub-5"
    assert db.commits == 1
    assert len(db.executed) == 2  # clash check + reload
    assert len(db.added) == 1
    created = db.added[0]
    assert created.owner_user_id == 5
    assert created.oidc_subject == "sub-5"
    assert created.tool_exposure_mode == "search"
    assert created.api_key_hash == hash_token(out.api_key)
    assert captured["invalidate"] == [42]
    assert captured["notify"] == [[42]]
    assert [event["operation"] for event in captured["audit"]] == ["agent_created"]
    assert set(captured["audit"][0]["details"]) == {
        "agent_id",
        "agent_name",
        "workspace_id",
        "policy_ids",
        "policy_names",
        "key_prefix",
        "auth_type",
    }


async def test_create_agent_user_scope_pins_owner_and_omits_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_side_effects(monkeypatch)
    loaded = _agent(agent_id=42, owner_user_id=7)
    db = _FakeSession(
        results=[_Result(None), _Result(loaded)],
        workspace=_workspace(),
        membership=WorkspaceMember(workspace_id=1, user_id=7, role="admin"),
    )
    write = _write(owner_user_id=999, oidc_subject="ignored")
    await create_agent(db, write, user_scope(7), _user_auth())

    created = db.added[0]
    assert created.owner_user_id == 7
    assert created.oidc_subject is None
    assert db.commits == 1
    assert len(db.executed) == 2  # clash check + reload


# --- update ---------------------------------------------------------------


async def test_update_agent_rejects_workspace_change() -> None:
    with pytest.raises(HTTPException) as exc:
        await update_agent(_FakeSession(), _agent(), _write(workspace_id=2), admin_scope())
    assert exc.value.status_code == 400
    assert exc.value.detail == "agent workspace is immutable"


async def test_update_agent_admin_scope_applies_body_owner_and_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_side_effects(monkeypatch)
    agent = _agent(agent_id=5, owner_user_id=1, oidc_subject="old")
    db = _FakeSession(results=[_Result(None), _Result(agent)])
    write = _write(
        name="renamed",
        enabled=False,
        auth_type="oidc",
        tool_exposure_mode="full",
        owner_user_id=6,
        oidc_subject="new-sub",
    )
    out = await update_agent(db, agent, write, admin_scope())

    assert agent.name == "renamed"
    assert agent.enabled is False
    assert agent.owner_user_id == 6
    assert agent.oidc_subject == "new-sub"
    assert agent.policies == []
    assert out.oidc_subject == "new-sub"
    assert db.commits == 1
    assert len(db.executed) == 2  # clash check + reload
    assert captured["invalidate"] == [5]
    assert [event["operation"] for event in captured["audit"]] == ["agent_updated"]
    assert set(captured["audit"][0]["details"]) == {
        "agent_id",
        "agent_name",
        "workspace_id",
        "enabled",
        "policy_ids",
        "policy_names",
    }


async def test_update_agent_user_scope_pins_owner_and_preserves_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_side_effects(monkeypatch)
    agent = _agent(agent_id=5, owner_user_id=7, oidc_subject="keep")
    db = _FakeSession(
        results=[_Result(None), _Result(agent)],
        membership=WorkspaceMember(workspace_id=1, user_id=7, role="admin"),
    )
    write = _write(owner_user_id=999, oidc_subject="ignored")
    out = await update_agent(db, agent, write, user_scope(7), _user_auth())

    assert agent.owner_user_id == 7
    assert agent.oidc_subject == "keep"
    assert out.oidc_subject == "keep"
    assert db.commits == 1
    assert len(db.executed) == 2  # clash check + reload


async def test_update_agent_replaces_policies_only_when_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_side_effects(monkeypatch)
    agent = _agent(agent_id=5)
    policy = Policy(
        id=9,
        name="policy",
        workspace_id=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    policy.permissions = []
    db = _FakeSession(results=[_Result(None), _Result([policy]), _Result(agent)])
    await update_agent(db, agent, _write(policy_ids=[9]), admin_scope())
    assert agent.policies == [policy]
    assert db.commits == 1
    assert len(db.executed) == 3  # clash check + policy load + reload


# --- rotate ---------------------------------------------------------------


async def test_rotate_agent_key_commits_reloads_invalidates_and_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_side_effects(monkeypatch)
    agent = _agent(agent_id=5, owner_user_id=7, oidc_subject="sub")
    old_prefix = agent.key_prefix
    db = _FakeSession(
        results=[_Result(agent)],
        membership=WorkspaceMember(workspace_id=1, user_id=7, role="admin"),
    )
    out = await rotate_agent_key(db, agent, user_scope(7), _user_auth())

    assert out.api_key
    assert out.oidc_subject == "sub"
    assert agent.api_key_hash == hash_token(out.api_key)
    assert agent.key_prefix != old_prefix
    assert db.commits == 1
    assert len(db.executed) == 1  # reload
    assert captured["invalidate"] == [5]
    assert [event["operation"] for event in captured["audit"]] == ["agent_key_rotated"]
    assert set(captured["audit"][0]["details"]) == {
        "agent_id",
        "agent_name",
        "workspace_id",
        "old_key_prefix",
        "new_key_prefix",
    }


# --- delete ---------------------------------------------------------------


async def test_delete_agent_commits_invalidates_and_audits_union_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_side_effects(monkeypatch)
    agent = _agent(agent_id=5, owner_user_id=7)
    agent.policies = [Policy(id=9, name="policy", workspace_id=1)]
    db = _FakeSession(membership=WorkspaceMember(workspace_id=1, user_id=7, role="admin"))

    await delete_agent(db, agent, user_scope(7), _user_auth())

    assert db.deleted == [agent]
    assert db.commits == 1
    assert db.executed == []  # no reload after delete
    assert captured["invalidate"] == [5]
    event = captured["audit"][0]
    assert event["operation"] == "agent_deleted"
    assert set(event["details"]) == {
        "agent_id",
        "agent_name",
        "workspace_id",
        "key_prefix",
        "policy_ids",
    }
    assert event["details"]["policy_ids"] == [9]
