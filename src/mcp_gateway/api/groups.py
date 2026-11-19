"""Admin API: group (team) management."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.schemas.groups import (
    GroupIn,
    GroupMemberIn,
    GroupMemberOut,
    GroupMemberUpdate,
    GroupOut,
)
from mcp_gateway.api.services import admin_audit_ctx, commit_refresh
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.group_sync import (
    add_group_member_to_workspaces,
    remove_group_member_from_workspaces,
)
from mcp_gateway.db.models import Group, GroupMember, User
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.handle import mcp_slug
from mcp_gateway.proxy.audit import details, record_audit

router = APIRouter(
    prefix="/api/admin/groups",
    tags=["admin-groups"],
    dependencies=[Depends(require_admin)],
)


def _member_out(member: GroupMember, user: User) -> GroupMemberOut:
    return GroupMemberOut(
        group_id=member.group_id,
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=member.role,
        joined_at=member.joined_at,
    )


@router.get("", response_model=list[GroupOut])
async def list_groups(db: AsyncSession = Depends(get_session)) -> list[GroupOut]:
    groups = (await db.execute(select(Group).order_by(Group.name))).scalars().all()
    return [GroupOut.model_validate(g) for g in groups]


@router.post("", status_code=201, response_model=GroupOut)
async def create_group(
    body: GroupIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> GroupOut:
    if (await db.execute(select(Group).where(Group.name == body.name))).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="group name already exists")
    slug = mcp_slug(body.name)
    if (await db.execute(select(Group).where(Group.slug == slug))).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="group slug already exists")

    group = Group(name=body.name, slug=slug, description=body.description)
    db.add(group)
    await commit_refresh(db, group)

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="group_created",
        details=details(group_id=group.id, group_name=group.name),
    )
    return GroupOut.model_validate(group)


@router.get("/{group_id}", response_model=GroupOut)
async def get_group(
    group_id: int,
    db: AsyncSession = Depends(get_session),
) -> GroupOut:
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")
    return GroupOut.model_validate(group)


@router.put("/{group_id}", response_model=GroupOut)
async def update_group(
    group_id: int,
    body: GroupIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> GroupOut:
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")
    clash = (
        await db.execute(select(Group).where(Group.name == body.name, Group.id != group_id))
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="group name already exists")
    previous_name = group.name
    group.name = body.name
    group.description = body.description
    await commit_refresh(db, group)

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="group_updated",
        details=details(group_id=group.id, group_name=group.name, previous_name=previous_name),
    )
    return GroupOut.model_validate(group)


@router.delete("/{group_id}", status_code=204)
async def delete_group(
    group_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")

    name = group.name
    # Cascade removes group_members, workspace_groups, and group-sourced
    # workspace_members via FK ON DELETE CASCADE.
    await db.delete(group)
    await db.commit()

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="group_deleted",
        details=details(group_id=group_id, group_name=name),
    )


# --- Group Members ---


@router.get("/{group_id}/members", response_model=list[GroupMemberOut])
async def list_group_members(
    group_id: int,
    db: AsyncSession = Depends(get_session),
) -> list[GroupMemberOut]:
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")

    stmt = (
        select(GroupMember, User)
        .join(User, GroupMember.user_id == User.id)
        .where(GroupMember.group_id == group_id)
    )
    rows = (await db.execute(stmt)).all()
    return [_member_out(member, user) for member, user in rows]


@router.post("/{group_id}/members", status_code=201, response_model=GroupMemberOut)
async def add_group_member(
    group_id: int,
    body: GroupMemberIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> GroupMemberOut:
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")
    user = await db.get(User, body.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    if await db.get(GroupMember, {"group_id": group_id, "user_id": body.user_id}) is not None:
        raise HTTPException(status_code=409, detail="user is already a member of this group")

    member = GroupMember(group_id=group_id, user_id=body.user_id, role=body.role)
    db.add(member)
    await db.flush()
    await add_group_member_to_workspaces(db, group_id, body.user_id)
    await commit_refresh(db, member)

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="group_member_added",
        details=details(
            group_id=group_id, group_name=group.name, user_id=user.id, username=user.username
        ),
    )
    return _member_out(member, user)


@router.patch("/{group_id}/members/{user_id}", response_model=GroupMemberOut)
async def update_group_member(
    group_id: int,
    user_id: int,
    body: GroupMemberUpdate,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> GroupMemberOut:
    member = await db.get(GroupMember, {"group_id": group_id, "user_id": user_id})
    if member is None:
        raise HTTPException(status_code=404, detail="group member not found")
    member.role = body.role
    await commit_refresh(db, member)
    user = await db.get(User, user_id)
    assert user is not None

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="group_member_updated",
        details=details(group_id=group_id, user_id=user_id, role=body.role),
    )
    return _member_out(member, user)


@router.delete("/{group_id}/members/{user_id}", status_code=204)
async def remove_group_member(
    group_id: int,
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    member = await db.get(GroupMember, {"group_id": group_id, "user_id": user_id})
    if member is None:
        raise HTTPException(status_code=404, detail="group member not found")
    user = await db.get(User, user_id)

    await db.delete(member)
    await remove_group_member_from_workspaces(db, group_id, user_id)
    await db.commit()

    await record_audit(
        ctx=admin_audit_ctx(request),
        operation="group_member_removed",
        details=details(
            group_id=group_id, user_id=user_id, username=user.username if user else None
        ),
    )
