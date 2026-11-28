"""User-facing API: workspace membership and sharing.

Workspace owners and admins can invite users, share with groups, and manage
roles without needing a superadmin. Access is gated by workspace role via
``require_workspace_role``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.schemas.groups import GroupOut
from mcp_gateway.api.schemas.workspaces import (
    WorkspaceIn,
    WorkspaceMemberIn,
    WorkspaceMemberOut,
    WorkspaceMemberUpdate,
    WorkspaceOut,
)
from mcp_gateway.api.services import (
    add_workspace_member_and_audit,
    audit_ctx,
    create_workspace_record,
    remove_workspace_member_and_audit,
    update_workspace_member_and_audit,
    workspace_member_list,
)
from mcp_gateway.auth.dependencies import (
    AuthenticatedUser,
    current_user_or_admin,
    has_role,
    require_workspace_role,
)
from mcp_gateway.db.group_sync import share_group_with_workspace, unshare_group_from_workspace
from mcp_gateway.db.models import (
    Group,
    User,
    Workspace,
    WorkspaceGroup,
    WorkspaceMember,
)
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import AuditContext, details, record_audit

router = APIRouter(prefix="/api/workspaces", tags=["user-workspaces"])


def _reject_group_managed(member: WorkspaceMember) -> None:
    if member.source_group_id is not None:
        raise HTTPException(
            status_code=400,
            detail="membership is managed by a shared group; change the group share instead",
        )


async def _count_owners(db: AsyncSession, workspace_id: int) -> int:
    rows = (
        await db.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.role == "owner",
            )
        )
    ).scalars().all()
    return len(rows)


def _audit_ctx(request: Request, auth: AuthenticatedUser) -> AuditContext:
    """Build the audit context for a user/admin-facing request."""
    if auth.is_admin:
        return audit_ctx(request, "admin", str(request.state.admin_user_id))
    return audit_ctx(request, "user", str(auth.user.id) if auth.user else None)


@router.post("", status_code=201, response_model=WorkspaceOut)
async def create_my_workspace(
    body: WorkspaceIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> WorkspaceOut:
    """Create a workspace and make the authenticated OIDC user its owner."""
    if auth.is_admin:
        raise HTTPException(
            status_code=403, detail="admin accounts create workspaces via /api/admin/workspaces"
        )
    assert auth.user is not None

    ws = await create_workspace_record(db, body)
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=auth.user.id, role="owner"))
    await db.commit()

    await record_audit(
        ctx=_audit_ctx(request, auth),
        operation="workspace_created",
        workspace_id=ws.id,
        details=details(
            workspace_id=ws.id,
            workspace_name=ws.name,
            owner_user_id=auth.user.id,
        ),
    )
    return WorkspaceOut.model_validate(ws)


@router.get("", response_model=list[WorkspaceOut])
async def list_my_workspaces(
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> list[WorkspaceOut]:
    if auth.is_admin:
        stmt = select(Workspace).order_by(Workspace.name)
    elif auth.user is not None:
        stmt = (
            select(Workspace)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == auth.user.id)
            .order_by(Workspace.name)
        )
    else:
        return []
    return [WorkspaceOut.model_validate(w) for w in (await db.execute(stmt)).scalars().all()]


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_my_workspace(
    workspace_id: int,
    membership: WorkspaceMember | None = Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
) -> WorkspaceOut:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return WorkspaceOut.model_validate(ws)


class InvitableUserOut(BaseModel):
    """A user that a workspace owner/admin can invite."""

    id: int
    username: str
    display_name: str | None = None
    email: str | None = None


@router.get("/{workspace_id}/invitable-users", response_model=list[InvitableUserOut])
async def list_invitable_users(
    workspace_id: int,
    membership: WorkspaceMember | None = Depends(require_workspace_role("admin")),
    db: AsyncSession = Depends(get_session),
) -> list[InvitableUserOut]:
    """List enabled users that can be invited to this workspace."""
    users = (
        await db.execute(select(User).where(User.enabled.is_(True)).order_by(User.username))
    ).scalars().all()
    return [
        InvitableUserOut(
            id=u.id, username=u.username, display_name=u.display_name, email=u.email
        )
        for u in users
    ]


@router.get("/{workspace_id}/invitable-groups", response_model=list[GroupOut])
async def list_invitable_groups(
    workspace_id: int,
    membership: WorkspaceMember | None = Depends(require_workspace_role("admin")),
    db: AsyncSession = Depends(get_session),
) -> list[GroupOut]:
    """List groups that can be shared with this workspace."""
    groups = (await db.execute(select(Group).order_by(Group.name))).scalars().all()
    return [GroupOut.model_validate(g) for g in groups]


@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberOut])
async def list_workspace_members(
    workspace_id: int,
    membership: WorkspaceMember | None = Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
) -> list[WorkspaceMemberOut]:
    return await workspace_member_list(db, workspace_id)


@router.post("/{workspace_id}/members", status_code=201, response_model=WorkspaceMemberOut)
async def add_workspace_member(
    workspace_id: int,
    body: WorkspaceMemberIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    membership: WorkspaceMember | None = Depends(require_workspace_role("admin")),
    db: AsyncSession = Depends(get_session),
) -> WorkspaceMemberOut:
    # Only owners can grant the owner role.
    if body.role == "owner" and not (
        auth.is_admin or (membership and has_role(membership.role, "owner"))
    ):
        raise HTTPException(status_code=403, detail="only owners can grant the owner role")

    return await add_workspace_member_and_audit(
        db,
        workspace_id,
        body.user_id,
        body.role,
        ctx=_audit_ctx(request, auth),
    )


@router.patch("/{workspace_id}/members/{user_id}", response_model=WorkspaceMemberOut)
async def update_workspace_member(
    workspace_id: int,
    user_id: int,
    body: WorkspaceMemberUpdate,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    membership: WorkspaceMember | None = Depends(require_workspace_role("admin")),
    db: AsyncSession = Depends(get_session),
) -> WorkspaceMemberOut:
    # Only owners can grant or revoke owner.
    actual = membership.role if membership else "owner"
    if not auth.is_admin and not has_role(actual, "owner"):
        target = await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})
        if target is not None and (target.role == "owner" or body.role == "owner"):
            raise HTTPException(status_code=403, detail="only owners can change owner roles")

    target = await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})
    if target is None:
        raise HTTPException(status_code=404, detail="member not found")
    _reject_group_managed(target)
    if target.role == "owner" and body.role != "owner":
        if await _count_owners(db, workspace_id) <= 1:
            raise HTTPException(status_code=400, detail="cannot demote the last owner")
    user = await db.get(User, user_id)
    assert user is not None

    return await update_workspace_member_and_audit(
        db, workspace_id, target, user, body.role, ctx=_audit_ctx(request, auth)
    )


@router.delete("/{workspace_id}/members/{user_id}", status_code=204)
async def remove_workspace_member(
    workspace_id: int,
    user_id: int,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    membership: WorkspaceMember | None = Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
) -> None:
    actual = membership.role if membership else "owner"
    is_self = auth.user is not None and auth.user.id == user_id
    if not is_self and not (auth.is_admin or has_role(actual, "admin")):
        raise HTTPException(status_code=403, detail="insufficient_workspace_role")

    target = await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})
    if target is None:
        raise HTTPException(status_code=404, detail="member not found")
    _reject_group_managed(target)

    # Prevent removing the last owner.
    if target.role == "owner" and await _count_owners(db, workspace_id) <= 1:
        raise HTTPException(status_code=400, detail="cannot remove the last owner")

    user = await db.get(User, user_id)
    await remove_workspace_member_and_audit(
        db, workspace_id, user_id, target, user, ctx=_audit_ctx(request, auth)
    )


# --- Workspace ↔ Group sharing ---


class ShareGroupIn(BaseModel):
    group_id: int
    role: str = Field(default="member", pattern="^(owner|admin|member)$")


@router.get("/{workspace_id}/groups", response_model=list[GroupOut])
async def list_workspace_groups(
    workspace_id: int,
    membership: WorkspaceMember | None = Depends(require_workspace_role("member")),
    db: AsyncSession = Depends(get_session),
) -> list[GroupOut]:
    stmt = (
        select(Group)
        .join(WorkspaceGroup, WorkspaceGroup.group_id == Group.id)
        .where(WorkspaceGroup.workspace_id == workspace_id)
        .order_by(Group.name)
    )
    return [GroupOut.model_validate(g) for g in (await db.execute(stmt)).scalars().all()]


@router.post("/{workspace_id}/groups", status_code=201, response_model=GroupOut)
async def share_workspace_group(
    workspace_id: int,
    body: ShareGroupIn,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    membership: WorkspaceMember | None = Depends(require_workspace_role("admin")),
    db: AsyncSession = Depends(get_session),
) -> GroupOut:
    # Only owners can grant the owner role.
    if body.role == "owner" and not (
        auth.is_admin or (membership and has_role(membership.role, "owner"))
    ):
        raise HTTPException(status_code=403, detail="only owners can grant the owner role")

    group = await db.get(Group, body.group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")
    existing = await db.get(WorkspaceGroup, {"workspace_id": workspace_id, "group_id": group.id})
    if existing is not None:
        raise HTTPException(status_code=409, detail="group is already shared with this workspace")

    await share_group_with_workspace(db, group.id, workspace_id, body.role)
    await db.commit()

    await record_audit(
        ctx=_audit_ctx(request, auth),
        operation="workspace_group_shared",
        workspace_id=workspace_id,
        details=details(
            workspace_id=workspace_id, group_id=group.id, group_name=group.name, role=body.role
        ),
    )
    return GroupOut.model_validate(group)


@router.delete("/{workspace_id}/groups/{group_id}", status_code=204)
async def unshare_workspace_group(
    workspace_id: int,
    group_id: int,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    membership: WorkspaceMember | None = Depends(require_workspace_role("admin")),
    db: AsyncSession = Depends(get_session),
) -> None:
    share = await db.get(WorkspaceGroup, {"workspace_id": workspace_id, "group_id": group_id})
    if share is None:
        raise HTTPException(status_code=404, detail="group share not found")
    group = await db.get(Group, group_id)

    await unshare_group_from_workspace(db, group_id, workspace_id)
    await db.commit()

    await record_audit(
        ctx=_audit_ctx(request, auth),
        operation="workspace_group_unshared",
        workspace_id=workspace_id,
        details=details(
            workspace_id=workspace_id, group_id=group_id, group_name=group.name if group else None
        ),
    )


# --- Ownership transfer ---


class TransferOwnershipBody(BaseModel):
    new_owner_id: int


@router.post("/{workspace_id}/transfer", status_code=204)
async def transfer_ownership(
    workspace_id: int,
    body: TransferOwnershipBody,
    request: Request,
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    membership: WorkspaceMember | None = Depends(require_workspace_role("owner")),
    db: AsyncSession = Depends(get_session),
) -> None:
    target = await db.get(
        WorkspaceMember, {"workspace_id": workspace_id, "user_id": body.new_owner_id}
    )
    if target is None:
        raise HTTPException(status_code=404, detail="target user is not a member of this workspace")

    if auth.user is not None:
        old_owner = await db.get(
            WorkspaceMember, {"workspace_id": workspace_id, "user_id": auth.user.id}
        )
        if old_owner is not None and old_owner.user_id != body.new_owner_id:
            old_owner.role = "admin"
    target.role = "owner"
    await db.commit()

    await record_audit(
        ctx=_audit_ctx(request, auth),
        operation="workspace_ownership_transferred",
        workspace_id=workspace_id,
        details=details(workspace_id=workspace_id, new_owner_id=body.new_owner_id),
    )
