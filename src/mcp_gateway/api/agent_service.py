"""Shared agent service: the single home for agent mechanics.

Both agent routers (admin ``api/agents.py`` and user ``api/user_agents.py``)
delegate every agent mechanic here: loading/list statements, owner scoping,
name-clash checks, workspace authorization, response mapping, key issuance,
grant-cache invalidation, audit payloads and the four mutations.

The routers keep only dependency wiring, request-schema parsing, scope
selection and the service call, so the IDOR boundary (owner scoping), the
key-issuance block, grant invalidation and audit details have exactly one
definition each.

``AgentScope`` parameterizes an operation by authorization:
``admin_scope()`` has no owner restriction and may set ``oidc_subject``,
while ``user_scope(user_id)`` pins every read/write to that owner and
requires workspace-admin membership for mutations.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.schemas.agents import AgentCreateOut, AgentOut
from mcp_gateway.api.services import agent_out, load_policies
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import (
    AuthenticatedUser,
    get_workspace_membership,
    has_role,
)
from mcp_gateway.auth.keys import generate_agent_api_key, hash_token, key_prefix
from mcp_gateway.config_reader import ConfigReader
from mcp_gateway.db.models import Agent, Policy, Workspace
from mcp_gateway.proxy.rbac import invalidate_grant_cache, notify_grant_cache_invalidated


@dataclass(frozen=True)
class AgentScope:
    """Authorization context for one agent operation.

    ``owner_user_id`` is added to every WHERE clause only when non-None: it is
    the IDOR boundary, so a user scope must never be widened to ``None``.
    ``set_oidc_subject`` is admin-only: user routes never write the immutable
    OIDC binding. ``require_workspace_admin`` gates the user mutations.
    """

    owner_user_id: int | None = None
    set_oidc_subject: bool = False
    require_workspace_admin: bool = False


def admin_scope() -> AgentScope:
    """Admin routes: no owner restriction, body owns oidc_subject, no WS check."""
    return AgentScope(set_oidc_subject=True)


def user_scope(user_id: int) -> AgentScope:
    """User routes: scoped to the caller, never touches oidc_subject."""
    return AgentScope(owner_user_id=user_id, require_workspace_admin=True)


@dataclass(frozen=True)
class AgentWrite:
    """Normalized write payload shared by ``AgentIn`` and ``UserAgentIn``.

    The user schema has no owner/subject fields, so they default to None and
    are ignored under ``user_scope`` (the owner is pinned to the caller and the
    subject is never written).
    """

    name: str
    workspace_id: int
    enabled: bool = True
    auth_type: str = "api_key"
    tool_exposure_mode: str | None = None
    policy_ids: list[int] | None = None
    owner_user_id: int | None = None
    oidc_subject: str | None = None


def _agent_options():
    return (
        selectinload(Agent.workspace),
        selectinload(Agent.policies).selectinload(Policy.permissions),
        selectinload(Agent.owner),
    )


def agent_load_stmt(agent_id: int, *, owner_user_id: int | None = None) -> Select[Agent]:
    stmt = select(Agent).where(Agent.id == agent_id)
    if owner_user_id is not None:
        stmt = stmt.where(Agent.owner_user_id == owner_user_id)
    return stmt.options(*_agent_options())


def agent_list_stmt(workspace_id: int, *, owner_user_id: int | None = None) -> Select[Agent]:
    stmt = select(Agent).where(Agent.workspace_id == workspace_id)
    if owner_user_id is not None:
        stmt = stmt.where(Agent.owner_user_id == owner_user_id)
    return stmt.options(*_agent_options()).order_by(Agent.name)


def agent_name_clash_stmt(
    workspace_id: int, name: str, *, exclude_agent_id: int | None = None
) -> Select[int]:
    stmt = select(Agent.id).where(Agent.name == name, Agent.workspace_id == workspace_id)
    if exclude_agent_id is not None:
        stmt = stmt.where(Agent.id != exclude_agent_id)
    return stmt


async def load_agent(
    db: AsyncSession, agent_id: int, *, owner_user_id: int | None = None
) -> Agent | None:
    return (
        await db.execute(agent_load_stmt(agent_id, owner_user_id=owner_user_id))
    ).scalar_one_or_none()


async def check_name_clash(
    db: AsyncSession,
    workspace_id: int,
    name: str,
    *,
    exclude_agent_id: int | None = None,
) -> None:
    stmt = agent_name_clash_stmt(workspace_id, name, exclude_agent_id=exclude_agent_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="agent name already exists in workspace")


async def ensure_workspace_admin(
    db: AsyncSession,
    workspace_id: int,
    auth: AuthenticatedUser,
) -> None:
    """Require admin/owner membership in ``workspace_id`` (superadmins bypass).

    This is the body/agent-derived analogue of ``require_workspace_role``: a
    FastAPI dependency cannot express it because the workspace id is not in
    the path -- it comes from the request body (create) or from the agent row
    loaded inside the handler (update/delete/rotate).
    """
    if auth.is_admin:
        return
    if auth.user is None:
        raise HTTPException(status_code=403, detail="insufficient_workspace_role")
    membership = await get_workspace_membership(db, workspace_id, auth.user.id)
    if membership is None or not has_role(membership.role, "admin"):
        raise HTTPException(status_code=403, detail="insufficient_workspace_role")


async def _ensure_scope_admin(
    db: AsyncSession,
    workspace_id: int,
    scope: AgentScope,
    auth: AuthenticatedUser | None,
) -> None:
    if not scope.require_workspace_admin:
        return
    if auth is None:
        raise RuntimeError("authenticated user is required for workspace-admin scope")
    await ensure_workspace_admin(db, workspace_id, auth)


def agent_out_with_subject(agent: Agent, *, reader: ConfigReader | None = None) -> AgentOut:
    """The one agent mapper: shared fields plus the OIDC subject.

    ``agent_out`` predates ``oidc_subject``; patching it here (rather than in
    each router) makes the admin and user views agree, which is the drift this
    slice fixes. ``reader`` is the request-scoped config view for URL fields.
    """
    return agent_out(agent, reader=reader).model_copy(update={"oidc_subject": agent.oidc_subject})


def _agent_key_prefix(reader: ConfigReader | None) -> str:
    """Configured agent key prefix from the injected reader.

    Falls back to the registry default only when no reader was supplied (unit
    tests and non-request callers); request paths always pass their snapshot.
    """
    from mcp_gateway.config_registry import CONFIG_SPECS

    spec = CONFIG_SPECS["agent_key_prefix"]
    if reader is None:
        return str(spec.default)
    return str(spec.validate(reader.get("agent_key_prefix", spec.default)))


def issue_agent_key(agent: Agent, prefix: str) -> str:
    """The one key-issuance block, shared by create and rotate."""
    raw_key = generate_agent_api_key(prefix)
    agent.api_key_hash = hash_token(raw_key)
    agent.key_prefix = key_prefix(raw_key)
    agent.key_issued_at = datetime.now(UTC)
    return raw_key


async def invalidate_agent_grants(db: AsyncSession, agent_id: int) -> None:
    """Drop this replica's grant and notify the others (called once per mutation)."""
    await invalidate_grant_cache(agent_id)
    await notify_grant_cache_invalidated(db, [agent_id])


async def _reload_agent(db: AsyncSession, agent: Agent, scope: AgentScope) -> Agent:
    loaded = await load_agent(db, agent.id, owner_user_id=scope.owner_user_id)
    if loaded is None:
        raise RuntimeError("agent is missing after reload")
    return loaded


async def _audit_agent_created(agent: Agent) -> None:
    await record_audit(
        operation="agent_created",
        workspace_id=agent.workspace_id,
        details=details(
            agent_id=agent.id,
            agent_name=agent.name,
            workspace_id=agent.workspace_id,
            policy_ids=[p.id for p in agent.policies],
            policy_names=[p.name for p in agent.policies],
            key_prefix=agent.key_prefix,
            auth_type=agent.auth_type,
        ),
    )


async def _audit_agent_updated(agent: Agent) -> None:
    await record_audit(
        operation="agent_updated",
        workspace_id=agent.workspace_id,
        details=details(
            agent_id=agent.id,
            agent_name=agent.name,
            workspace_id=agent.workspace_id,
            enabled=agent.enabled,
            policy_ids=[p.id for p in agent.policies],
            policy_names=[p.name for p in agent.policies],
        ),
    )


async def _audit_agent_deleted(
    *,
    agent_id: int,
    agent_name: str,
    workspace_id: int,
    key_prefix_value: str,
    policy_ids: list[int],
) -> None:
    await record_audit(
        operation="agent_deleted",
        workspace_id=workspace_id,
        details=details(
            agent_id=agent_id,
            agent_name=agent_name,
            workspace_id=workspace_id,
            key_prefix=key_prefix_value,
            policy_ids=policy_ids,
        ),
    )


async def _audit_agent_key_rotated(agent: Agent, old_key_prefix: str) -> None:
    await record_audit(
        operation="agent_key_rotated",
        workspace_id=agent.workspace_id,
        details=details(
            agent_id=agent.id,
            agent_name=agent.name,
            workspace_id=agent.workspace_id,
            old_key_prefix=old_key_prefix,
            new_key_prefix=agent.key_prefix,
        ),
    )


async def create_agent(
    db: AsyncSession,
    write: AgentWrite,
    scope: AgentScope,
    auth: AuthenticatedUser | None = None,
    *,
    reader: ConfigReader | None = None,
) -> AgentCreateOut:
    workspace = await db.get(Workspace, write.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    await _ensure_scope_admin(db, write.workspace_id, scope, auth)
    await check_name_clash(db, write.workspace_id, write.name)

    agent = Agent(
        name=write.name,
        workspace_id=write.workspace_id,
        enabled=write.enabled,
        auth_type=write.auth_type,
        owner_user_id=(
            scope.owner_user_id if scope.owner_user_id is not None else write.owner_user_id
        ),
        oidc_subject=write.oidc_subject if scope.set_oidc_subject else None,
        tool_exposure_mode=write.tool_exposure_mode,
    )
    raw_key = issue_agent_key(agent, _agent_key_prefix(reader))
    agent.policies = await load_policies(db, write.policy_ids or [], write.workspace_id)
    db.add(agent)
    await db.commit()

    loaded = await _reload_agent(db, agent, scope)
    await invalidate_agent_grants(db, loaded.id)
    await _audit_agent_created(loaded)
    out = agent_out_with_subject(loaded, reader=reader)
    return AgentCreateOut(**out.model_dump(), api_key=raw_key)


async def update_agent(
    db: AsyncSession,
    agent: Agent,
    write: AgentWrite,
    scope: AgentScope,
    auth: AuthenticatedUser | None = None,
    *,
    reader: ConfigReader | None = None,
) -> AgentOut:
    if write.workspace_id != agent.workspace_id:
        raise HTTPException(status_code=400, detail="agent workspace is immutable")
    await _ensure_scope_admin(db, agent.workspace_id, scope, auth)
    await check_name_clash(db, agent.workspace_id, write.name, exclude_agent_id=agent.id)

    agent.name = write.name
    agent.enabled = write.enabled
    agent.auth_type = write.auth_type  # type: ignore[assignment]
    agent.tool_exposure_mode = write.tool_exposure_mode
    if scope.owner_user_id is not None:
        agent.owner_user_id = scope.owner_user_id
    else:
        agent.owner_user_id = write.owner_user_id
    if scope.set_oidc_subject:
        agent.oidc_subject = write.oidc_subject
    if write.policy_ids is not None:
        agent.policies = await load_policies(db, write.policy_ids, agent.workspace_id)
    await db.commit()

    loaded = await _reload_agent(db, agent, scope)
    await invalidate_agent_grants(db, loaded.id)
    await _audit_agent_updated(loaded)
    return agent_out_with_subject(loaded, reader=reader)


async def rotate_agent_key(
    db: AsyncSession,
    agent: Agent,
    scope: AgentScope,
    auth: AuthenticatedUser | None = None,
    *,
    reader: ConfigReader | None = None,
) -> AgentCreateOut:
    await _ensure_scope_admin(db, agent.workspace_id, scope, auth)
    old_key_prefix = agent.key_prefix
    raw_key = issue_agent_key(agent, _agent_key_prefix(reader))
    await db.commit()

    loaded = await _reload_agent(db, agent, scope)
    await invalidate_agent_grants(db, loaded.id)
    await _audit_agent_key_rotated(loaded, old_key_prefix)
    out = agent_out_with_subject(loaded, reader=reader)
    return AgentCreateOut(**out.model_dump(), api_key=raw_key)


async def delete_agent(
    db: AsyncSession,
    agent: Agent,
    scope: AgentScope,
    auth: AuthenticatedUser | None = None,
) -> None:
    await _ensure_scope_admin(db, agent.workspace_id, scope, auth)
    agent_id = agent.id
    previous_name = agent.name
    previous_key_prefix = agent.key_prefix
    workspace_id = agent.workspace_id
    policy_ids = [p.id for p in agent.policies]
    await db.delete(agent)
    await db.commit()

    await invalidate_agent_grants(db, agent_id)
    await _audit_agent_deleted(
        agent_id=agent_id,
        agent_name=previous_name,
        workspace_id=workspace_id,
        key_prefix_value=previous_key_prefix,
        policy_ids=policy_ids,
    )
