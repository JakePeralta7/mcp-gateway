"""User API: agent management for OIDC-authenticated users.

Users see only their own agents (scoped by owner_user_id).
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.schemas.agents import AgentCreateOut, AgentOut
from mcp_gateway.api.services import agent_out, load_policies
from mcp_gateway.auth.dependencies import (
    AuthenticatedUser,
    current_user_or_admin,
    get_workspace_membership,
    has_role,
)
from mcp_gateway.auth.keys import generate_agent_api_key, hash_token, key_prefix
from mcp_gateway.db.models import Agent, Policy, Workspace
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import details, record_audit
from mcp_gateway.proxy.rbac import invalidate_grant_cache, notify_grant_cache_invalidated

router = APIRouter(prefix="/api/user/agents", tags=["user-agents"])


class UserAgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    workspace_id: int
    policy_ids: list[int] | None = None
    enabled: bool = True
    auth_type: Literal["api_key", "oidc"] = "api_key"
    tool_exposure_mode: Literal["full", "search"] | None = None


async def _load_agent_for_user(
    db: AsyncSession, agent_id: int, user_id: int
) -> Agent | None:
    stmt = (
        select(Agent)
        .where(Agent.id == agent_id, Agent.owner_user_id == user_id)
        .options(
            selectinload(Agent.workspace),
            selectinload(Agent.policies).selectinload(Policy.permissions),
            selectinload(Agent.owner),
        )
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _require_workspace_admin(
    db: AsyncSession,
    workspace_id: int,
    auth: AuthenticatedUser,
) -> None:
    """Agent self-service requires workspace admin/owner (superadmins bypass)."""
    if auth.is_admin:
        return
    if auth.user is None:
        raise RuntimeError("authenticated user is required")
    membership = await get_workspace_membership(db, workspace_id, auth.user.id)
    if membership is None or not has_role(membership.role, "admin"):
        raise HTTPException(status_code=403, detail="insufficient_workspace_role")


async def _check_name_clash(
    db: AsyncSession,
    workspace_id: int,
    name: str,
    *,
    exclude_agent_id: int | None = None,
) -> None:
    stmt = select(Agent.id).where(
        Agent.name == name,
        Agent.workspace_id == workspace_id,
    )
    if exclude_agent_id is not None:
        stmt = stmt.where(Agent.id != exclude_agent_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="agent name already exists in workspace")


@router.get("", response_model=list[AgentOut])
async def list_my_agents(
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
) -> list[AgentOut]:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")

    stmt = (
        select(Agent)
        .where(Agent.workspace_id == workspace_id, Agent.owner_user_id == auth.user.id)
        .options(
            selectinload(Agent.workspace),
            selectinload(Agent.policies).selectinload(Policy.permissions),
            selectinload(Agent.owner),
        )
        .order_by(Agent.name)
    )
    agents = (await db.execute(stmt)).scalars().all()
    return [agent_out(a) for a in agents]


@router.post("", status_code=201, response_model=AgentCreateOut)
async def create_my_agent(
    body: UserAgentIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> AgentCreateOut:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")

    workspace = await db.get(Workspace, body.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    # Creating agents requires admin/owner role in the workspace (superadmins bypass).
    await _require_workspace_admin(db, body.workspace_id, auth)
    await _check_name_clash(db, body.workspace_id, body.name)

    raw_key = generate_agent_api_key()
    agent = Agent(
        name=body.name,
        workspace_id=body.workspace_id,
        api_key_hash=hash_token(raw_key),
        key_prefix=key_prefix(raw_key),
        enabled=body.enabled,
        auth_type=body.auth_type,
        # The caller is always the owner — a user cannot create an agent on
        # someone else's behalf. OIDC JWTs must match this user's username.
        owner_user_id=auth.user.id,
        tool_exposure_mode=body.tool_exposure_mode,
    )
    agent.policies = await load_policies(db, body.policy_ids or [], body.workspace_id)
    db.add(agent)
    await db.commit()
    await invalidate_grant_cache(agent.id)
    await notify_grant_cache_invalidated(db, [agent.id])

    stmt = (
        select(Agent)
        .where(Agent.id == agent.id)
        .options(
            selectinload(Agent.workspace),
            selectinload(Agent.policies).selectinload(Policy.permissions),
            selectinload(Agent.owner),
        )
    )
    agent = (await db.execute(stmt)).scalar_one()
    if agent is None:
        raise RuntimeError("agent is missing after reload")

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
    out = agent_out(agent)
    return AgentCreateOut(**out.model_dump(), api_key=raw_key)


@router.get("/{agent_id}", response_model=AgentOut)
async def get_my_agent(
    agent_id: int,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> AgentOut:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")

    agent = await _load_agent_for_user(db, agent_id, auth.user.id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return agent_out(agent)


@router.put("/{agent_id}", response_model=AgentOut)
async def update_my_agent(
    agent_id: int,
    body: UserAgentIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> AgentOut:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")

    agent = await _load_agent_for_user(db, agent_id, auth.user.id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    if body.workspace_id != agent.workspace_id:
        raise HTTPException(status_code=400, detail="agent workspace is immutable")

    await _require_workspace_admin(db, agent.workspace_id, auth)
    await _check_name_clash(db, agent.workspace_id, body.name, exclude_agent_id=agent_id)

    agent.name = body.name
    agent.enabled = body.enabled
    agent.auth_type = body.auth_type  # type: ignore[assignment]
    agent.tool_exposure_mode = body.tool_exposure_mode
    agent.owner_user_id = auth.user.id
    if body.policy_ids is not None:
        agent.policies = await load_policies(db, body.policy_ids, agent.workspace_id)
    await db.commit()
    await invalidate_grant_cache(agent_id)
    await notify_grant_cache_invalidated(db, [agent_id])
    agent = await _load_agent_for_user(db, agent_id, auth.user.id)
    if agent is None:
        raise RuntimeError("agent is missing after reload")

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
    return agent_out(agent)


@router.delete("/{agent_id}", status_code=204)
async def delete_my_agent(
    agent_id: int,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> None:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")

    agent = await _load_agent_for_user(db, agent_id, auth.user.id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    await _require_workspace_admin(db, agent.workspace_id, auth)
    previous_name = agent.name
    previous_key_prefix = agent.key_prefix
    workspace_id = agent.workspace_id
    policy_ids = [p.id for p in agent.policies]
    await db.delete(agent)
    await db.commit()
    await invalidate_grant_cache(agent_id)
    await notify_grant_cache_invalidated(db, [agent_id])

    await record_audit(
        operation="agent_deleted",
        workspace_id=workspace_id,
        details=details(
            agent_id=agent_id,
            agent_name=previous_name,
            workspace_id=workspace_id,
            key_prefix=previous_key_prefix,
            policy_ids=policy_ids,
        ),
    )


@router.post("/{agent_id}/rotate-key", response_model=AgentCreateOut)
async def rotate_my_agent_key(
    agent_id: int,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> AgentCreateOut:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")

    agent = await _load_agent_for_user(db, agent_id, auth.user.id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    await _require_workspace_admin(db, agent.workspace_id, auth)

    old_key_prefix = agent.key_prefix
    raw_key = generate_agent_api_key()
    agent.api_key_hash = hash_token(raw_key)
    agent.key_prefix = key_prefix(raw_key)
    await db.commit()
    agent = await _load_agent_for_user(db, agent_id, auth.user.id)
    if agent is None:
        raise RuntimeError("agent is missing after reload")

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
    out = agent_out(agent)
    return AgentCreateOut(**out.model_dump(), api_key=raw_key)
