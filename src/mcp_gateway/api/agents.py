"""Admin API: agent (MCP client) management and API keys."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.schemas.agents import (
    AgentCreateOut,
    AgentIn,
    AgentOut,
    AgentPermissionPreview,
)
from mcp_gateway.api.services import agent_out, get_manager, load_policies
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.auth.keys import generate_agent_api_key, hash_token, key_prefix
from mcp_gateway.db.models import Agent, Policy, Workspace
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.tool_annotations import classify_tool_class
from mcp_gateway.proxy.audit import details, record_audit
from mcp_gateway.proxy.rbac import (
    invalidate_grant_cache,
    notify_grant_cache_invalidated,
    resolve_grant,
)

router = APIRouter(
    prefix="/api/admin/agents", tags=["admin-agents"], dependencies=[Depends(require_admin)]
)


async def _load_agent(db: AsyncSession, agent_id: int) -> Agent | None:
    stmt = (
        select(Agent)
        .where(Agent.id == agent_id)
        .options(
            selectinload(Agent.workspace),
            selectinload(Agent.policies).selectinload(Policy.permissions),
            selectinload(Agent.owner),
        )
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def _agent_out(agent: Agent) -> AgentOut:
    """Include the OIDC subject, which the shared mapper predates."""
    return agent_out(agent).model_copy(update={"oidc_subject": agent.oidc_subject})


@router.get("", response_model=list[AgentOut])
async def list_agents(
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
) -> list[AgentOut]:
    stmt = (
        select(Agent)
        .where(Agent.workspace_id == workspace_id)
        .options(
            selectinload(Agent.workspace),
            selectinload(Agent.policies).selectinload(Policy.permissions),
            selectinload(Agent.owner),
        )
        .order_by(Agent.name)
    )
    agents = (await db.execute(stmt)).scalars().all()
    return [_agent_out(a) for a in agents]


@router.post("", status_code=201, response_model=AgentCreateOut)
async def create_agent(
    body: AgentIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> AgentCreateOut:
    workspace = await db.get(Workspace, body.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    clash = (
        await db.execute(
            select(Agent).where(Agent.name == body.name, Agent.workspace_id == body.workspace_id)
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="agent name already exists in workspace")

    raw_key = generate_agent_api_key()
    agent = Agent(
        name=body.name,
        workspace_id=body.workspace_id,
        api_key_hash=hash_token(raw_key),
        key_prefix=key_prefix(raw_key),
        key_issued_at=datetime.now(UTC),
        enabled=body.enabled,
        auth_type=body.auth_type,
        owner_user_id=body.owner_user_id,
        oidc_subject=body.oidc_subject,
        tool_exposure_mode=body.tool_exposure_mode,
    )
    agent.policies = await load_policies(db, body.policy_ids or [], body.workspace_id)
    db.add(agent)
    await db.commit()
    loaded_agent = await _load_agent(db, agent.id)
    if loaded_agent is None:
        raise RuntimeError("agent is missing after reload")

    policy_ids = [p.id for p in loaded_agent.policies]
    policy_names = [p.name for p in loaded_agent.policies]
    await record_audit(
        operation="agent_created",
        workspace_id=loaded_agent.workspace_id,
        details=details(
            agent_id=loaded_agent.id,
            agent_name=loaded_agent.name,
            workspace_id=loaded_agent.workspace_id,
            policy_ids=policy_ids,
            policy_names=policy_names,
            key_prefix=loaded_agent.key_prefix,
            auth_type=loaded_agent.auth_type,
        ),
    )
    # Invalidate grant cache for the new agent (locally + cross-replica NOTIFY)
    await invalidate_grant_cache(loaded_agent.id)
    await notify_grant_cache_invalidated(db, [loaded_agent.id])
    out = _agent_out(loaded_agent)
    return AgentCreateOut(**out.model_dump(), api_key=raw_key)


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent(agent_id: int, db: AsyncSession = Depends(get_session)) -> AgentOut:
    agent = await _load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return _agent_out(agent)


@router.put("/{agent_id}", response_model=AgentOut)
async def update_agent(
    agent_id: int,
    body: AgentIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> AgentOut:
    agent = await _load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    if body.workspace_id != agent.workspace_id:
        raise HTTPException(status_code=400, detail="agent workspace is immutable")

    clash = (
        await db.execute(
            select(Agent).where(
                Agent.name == body.name,
                Agent.workspace_id == agent.workspace_id,
                Agent.id != agent_id,
            )
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="agent name already exists in workspace")

    agent.name = body.name
    agent.enabled = body.enabled
    agent.auth_type = body.auth_type  # type: ignore[assignment]
    agent.owner_user_id = body.owner_user_id
    agent.oidc_subject = body.oidc_subject
    agent.tool_exposure_mode = body.tool_exposure_mode
    if body.policy_ids is not None:
        agent.policies = await load_policies(db, body.policy_ids, agent.workspace_id)
    await db.commit()
    agent = await _load_agent(db, agent.id)
    if agent is None:
        raise RuntimeError("agent is missing after reload")

    policy_ids = [p.id for p in agent.policies]
    policy_names = [p.name for p in agent.policies]
    await record_audit(
        operation="agent_updated",
        workspace_id=agent.workspace_id,
        details=details(
            agent_id=agent.id,
            agent_name=agent.name,
            workspace_id=agent.workspace_id,
            policy_ids=policy_ids,
            policy_names=policy_names,
        ),
    )
    # Invalidate grant cache for the updated agent (locally + cross-replica NOTIFY)
    await invalidate_grant_cache(agent.id)
    await notify_grant_cache_invalidated(db, [agent.id])
    return _agent_out(agent)


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(
    agent_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    agent = await _load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    previous_name = agent.name
    previous_key_prefix = agent.key_prefix
    workspace_id = agent.workspace_id
    await db.delete(agent)
    await db.commit()
    # Invalidate grant cache for the deleted agent (locally + cross-replica NOTIFY)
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
        ),
    )


@router.post("/{agent_id}/rotate-key", response_model=AgentCreateOut)
async def rotate_key(
    agent_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> AgentCreateOut:
    agent = await _load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")

    old_key_prefix = agent.key_prefix
    raw_key = generate_agent_api_key()
    agent.api_key_hash = hash_token(raw_key)
    agent.key_prefix = key_prefix(raw_key)
    agent.key_issued_at = datetime.now(UTC)
    await db.commit()
    agent = await _load_agent(db, agent.id)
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
    out = _agent_out(agent)
    return AgentCreateOut(**out.model_dump(), api_key=raw_key)


@router.get("/{agent_id}/tools", response_model=list[AgentPermissionPreview])
async def agent_tools_preview(
    agent_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> list[AgentPermissionPreview]:
    agent = await _load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")

    grant = await resolve_grant(db, agent)
    manager = get_manager(request)
    preview: list[AgentPermissionPreview] = []
    for handle in manager.connected_handles():
        if handle.mcp.workspace_id != agent.workspace_id:
            continue
        tools = [
            f"{handle.ws_slug}__{handle.slug}__{t.name}"
            for t in handle.tools
            if grant.allows(handle.mcp.id, t.name, classify_tool_class(t))
        ]
        preview.append(
            AgentPermissionPreview(
                mcp_id=handle.mcp.id,
                mcp_name=handle.mcp.name,
                tools=sorted(tools),
            )
        )
    return preview
