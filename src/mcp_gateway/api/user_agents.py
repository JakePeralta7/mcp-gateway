"""User API: agent management for OIDC-authenticated users.

Users see only their own agents (scoped by owner_user_id).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.agent_service import (
    AgentScope,
    AgentWrite,
    agent_list_stmt,
    agent_out_with_subject,
    load_agent,
    user_scope,
)
from mcp_gateway.api.agent_service import (
    create_agent as create_agent_service,
)
from mcp_gateway.api.agent_service import (
    delete_agent as delete_agent_service,
)
from mcp_gateway.api.agent_service import (
    rotate_agent_key as rotate_agent_key_service,
)
from mcp_gateway.api.agent_service import (
    update_agent as update_agent_service,
)
from mcp_gateway.api.deps import get_runtime_snapshot
from mcp_gateway.api.schemas.agents import AgentCreateOut, AgentOut
from mcp_gateway.api.schemas.user_agents import UserAgentIn
from mcp_gateway.auth.dependencies import AuthenticatedUser, current_user_or_admin
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.db.session import get_session

router = APIRouter(prefix="/api/user/agents", tags=["user-agents"])


def _scope(auth: AuthenticatedUser) -> AgentScope:
    if auth.user is None:
        raise HTTPException(status_code=403, detail="admin users cannot use this endpoint")
    return user_scope(auth.user.id)


def _write(body: UserAgentIn) -> AgentWrite:
    return AgentWrite(
        name=body.name,
        workspace_id=body.workspace_id,
        enabled=body.enabled,
        auth_type=body.auth_type,
        tool_exposure_mode=body.tool_exposure_mode,
        policy_ids=body.policy_ids,
    )


@router.get("", response_model=list[AgentOut])
async def list_my_agents(
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> list[AgentOut]:
    scope = _scope(auth)
    agents = (
        (await db.execute(agent_list_stmt(workspace_id, owner_user_id=scope.owner_user_id)))
        .scalars()
        .all()
    )
    return [agent_out_with_subject(agent, reader=snapshot) for agent in agents]


@router.post("", status_code=201, response_model=AgentCreateOut)
async def create_my_agent(
    body: UserAgentIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentCreateOut:
    scope = _scope(auth)
    return await create_agent_service(db, _write(body), scope, auth, reader=snapshot)


@router.get("/{agent_id}", response_model=AgentOut)
async def get_my_agent(
    agent_id: int,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentOut:
    scope = _scope(auth)
    agent = await load_agent(db, agent_id, owner_user_id=scope.owner_user_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return agent_out_with_subject(agent, reader=snapshot)


@router.put("/{agent_id}", response_model=AgentOut)
async def update_my_agent(
    agent_id: int,
    body: UserAgentIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentOut:
    scope = _scope(auth)
    agent = await load_agent(db, agent_id, owner_user_id=scope.owner_user_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return await update_agent_service(db, agent, _write(body), scope, auth, reader=snapshot)


@router.delete("/{agent_id}", status_code=204)
async def delete_my_agent(
    agent_id: int,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> None:
    scope = _scope(auth)
    agent = await load_agent(db, agent_id, owner_user_id=scope.owner_user_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    await delete_agent_service(db, agent, scope, auth)


@router.post("/{agent_id}/rotate-key", response_model=AgentCreateOut)
async def rotate_my_agent_key(
    agent_id: int,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentCreateOut:
    scope = _scope(auth)
    agent = await load_agent(db, agent_id, owner_user_id=scope.owner_user_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return await rotate_agent_key_service(db, agent, scope, auth, reader=snapshot)
