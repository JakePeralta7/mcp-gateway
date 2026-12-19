"""Admin API: agent (MCP client) management and API keys."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.agent_service import (
    AgentWrite,
    admin_scope,
    agent_list_stmt,
    agent_out_with_subject,
    load_agent,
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
from mcp_gateway.api.schemas.agents import (
    AgentCreateOut,
    AgentIn,
    AgentOut,
    AgentPermissionPreview,
)
from mcp_gateway.api.services import get_manager
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.primitives import namespace_tool_name
from mcp_gateway.mcps.tool_annotations import classify_tool_class
from mcp_gateway.proxy.rbac import resolve_grant

router = APIRouter(
    prefix="/api/admin/agents", tags=["admin-agents"], dependencies=[Depends(require_admin)]
)


def _write(body: AgentIn) -> AgentWrite:
    return AgentWrite(
        name=body.name,
        workspace_id=body.workspace_id,
        enabled=body.enabled,
        auth_type=body.auth_type,
        tool_exposure_mode=body.tool_exposure_mode,
        policy_ids=body.policy_ids,
        owner_user_id=body.owner_user_id,
        oidc_subject=body.oidc_subject,
    )


@router.get("", response_model=list[AgentOut])
async def list_agents(
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> list[AgentOut]:
    agents = (await db.execute(agent_list_stmt(workspace_id))).scalars().all()
    return [agent_out_with_subject(agent, reader=snapshot) for agent in agents]


@router.post("", status_code=201, response_model=AgentCreateOut)
async def create_agent(
    body: AgentIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentCreateOut:
    return await create_agent_service(db, _write(body), admin_scope(), reader=snapshot)


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent(
    agent_id: int,
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentOut:
    agent = await load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return agent_out_with_subject(agent, reader=snapshot)


@router.put("/{agent_id}", response_model=AgentOut)
async def update_agent(
    agent_id: int,
    body: AgentIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentOut:
    agent = await load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return await update_agent_service(db, agent, _write(body), admin_scope(), reader=snapshot)


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(
    agent_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    agent = await load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    await delete_agent_service(db, agent, admin_scope())


@router.post("/{agent_id}/rotate-key", response_model=AgentCreateOut)
async def rotate_key(
    agent_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AgentCreateOut:
    agent = await load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return await rotate_agent_key_service(db, agent, admin_scope(), reader=snapshot)


@router.get("/{agent_id}/tools", response_model=list[AgentPermissionPreview])
async def agent_tools_preview(
    agent_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> list[AgentPermissionPreview]:
    agent = await load_agent(db, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")

    grant = await resolve_grant(db, agent, reader=snapshot)
    manager = get_manager(request)
    preview: list[AgentPermissionPreview] = []
    for handle in manager.connected_handles():
        if handle.mcp.workspace_id != agent.workspace_id:
            continue
        tools = [
            namespace_tool_name(handle.ws_slug, handle.slug, t.name)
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
