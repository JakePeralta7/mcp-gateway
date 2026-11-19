"""Admin API: workspace management.

Workspaces own MCP instances, agents, and roles. Deleting a workspace cascades
to all three (rows via DB-level ON DELETE CASCADE; containers and persistent
data volumes via the manager's next reconcile).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.schemas.workspaces import (
    WorkspaceIn,
    WorkspaceMemberIn,
    WorkspaceMemberOut,
    WorkspaceMemberUpdate,
    WorkspaceOut,
)
from mcp_gateway.api.services import (
    add_workspace_member_and_audit,
    admin_audit_ctx,
    commit_refresh,
    get_manager,
    remove_workspace_member_and_audit,
    update_workspace_member_and_audit,
    workspace_member_list,
)
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.models import User, Workspace, WorkspaceMember
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.handle import mcp_slug
from mcp_gateway.proxy.audit import details, record_audit

router = APIRouter(
    prefix="/api/admin/workspaces",
    tags=["admin-workspaces"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(db: AsyncSession = Depends(get_session)) -> list[WorkspaceOut]:
    ws = (await db.execute(select(Workspace).order_by(Workspace.name))).scalars().all()
    return [WorkspaceOut.model_validate(w) for w in ws]


@router.post("", status_code=201, response_model=WorkspaceOut)
async def create_workspace(
    body: WorkspaceIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> WorkspaceOut:
    name_clash = (
        await db.execute(select(Workspace).where(Workspace.name == body.name))
    ).scalar_one_or_none()
    if name_clash is not None:
        raise HTTPException(status_code=409, detail="workspace name already exists")
    slug = mcp_slug(body.name)
    if (await db.execute(select(Workspace).where(Workspace.slug == slug))).scalar_one_or_none():
        # Slugs are immutable (see update_workspace), so the name a workspace
        # was created with permanently reserves its slug even after a rename.
        raise HTTPException(
            status_code=409,
            detail="workspace slug already exists (slugs are fixed at creation and never change)",
        )

    ws = Workspace(name=body.name, slug=slug, description=body.description)
    db.add(ws)
    await commit_refresh(db, ws)

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="workspace_created",
        workspace_id=ws.id,
        details=details(workspace_id=ws.id, workspace_name=ws.name),
    )
    return WorkspaceOut.model_validate(ws)


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(
    workspace_id: int,
    db: AsyncSession = Depends(get_session),
) -> WorkspaceOut:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return WorkspaceOut.model_validate(ws)


@router.put("/{workspace_id}", response_model=WorkspaceOut)
async def update_workspace(
    workspace_id: int,
    body: WorkspaceIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> WorkspaceOut:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    clash = (
        await db.execute(
            select(Workspace).where(Workspace.name == body.name, Workspace.id != workspace_id)
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="workspace name already exists")

    # The slug is deliberately immutable: it is part of every namespaced tool
    # name (``{ws_slug}__{mcp_slug}__{tool}``) and of container/volume names.
    # Changing it here would silently rename the entire tool surface for every
    # agent in this workspace. slug is never derived from name after creation.
    previous_name = ws.name
    ws.name = body.name
    ws.description = body.description
    await commit_refresh(db, ws)

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="workspace_updated",
        workspace_id=ws.id,
        details=details(
            workspace_id=ws.id,
            workspace_name=ws.name,
            previous_name=previous_name,
        ),
    )
    return WorkspaceOut.model_validate(ws)


@router.delete("/{workspace_id}", status_code=204)
async def delete_workspace(
    workspace_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    remaining = (
        await db.execute(select(Workspace.id).where(Workspace.id != workspace_id).limit(1))
    ).scalar_one_or_none()
    if remaining is None:
        raise HTTPException(status_code=400, detail="cannot delete the last workspace")

    previous_name = ws.name
    await db.execute(delete(Workspace).where(Workspace.id == workspace_id))
    await db.commit()

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="workspace_deleted",
        details=details(workspace_id=workspace_id, workspace_name=previous_name),
    )
    await get_manager(request).tick()


# --- Workspace Members ---

@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberOut])
async def list_workspace_members(
    workspace_id: int,
    db: AsyncSession = Depends(get_session),
) -> list[WorkspaceMemberOut]:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return await workspace_member_list(db, workspace_id)


@router.post("/{workspace_id}/members", status_code=201, response_model=WorkspaceMemberOut)
async def add_workspace_member(
    workspace_id: int,
    body: WorkspaceMemberIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> WorkspaceMemberOut:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return await add_workspace_member_and_audit(
        db,
        workspace_id,
        body.user_id,
        body.role,
        ctx=admin_audit_ctx(request),
    )


@router.patch("/{workspace_id}/members/{user_id}", response_model=WorkspaceMemberOut)
async def update_workspace_member(
    workspace_id: int,
    user_id: int,
    body: WorkspaceMemberUpdate,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> WorkspaceMemberOut:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    member = await db.get(
        WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id}
    )
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")

    return await update_workspace_member_and_audit(
        db, workspace_id, member, user, body.role, ctx=admin_audit_ctx(request)
    )


@router.delete("/{workspace_id}/members/{user_id}", status_code=204)
async def remove_workspace_member(
    workspace_id: int,
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")

    member = await db.get(
        WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id}
    )
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    user = await db.get(User, user_id)

    await remove_workspace_member_and_audit(
        db, workspace_id, user_id, member, user, ctx=admin_audit_ctx(request)
    )
