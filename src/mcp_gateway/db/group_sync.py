"""Helpers to keep group-sourced workspace memberships in sync.

A group can be shared with a workspace (recorded in ``workspace_groups``),
which expands into one ``WorkspaceMember`` row per group member (tagged with
``source_group_id``). Individual memberships (``source_group_id IS NULL``)
always take precedence: if a user already has one, group syncing will not
overwrite or duplicate it.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.db.models import GroupMember, WorkspaceGroup, WorkspaceMember


async def add_group_member_to_workspaces(
    db: AsyncSession,
    group_id: int,
    user_id: int,
) -> int:
    """Add a user to every workspace shared with ``group_id``.

    Returns the number of workspace memberships created.
    """
    shares = (
        await db.execute(
            select(WorkspaceGroup.workspace_id, WorkspaceGroup.role).where(
                WorkspaceGroup.group_id == group_id
            )
        )
    ).all()
    created = 0
    for workspace_id, role in shares:
        existing = await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})
        if existing is not None:
            continue
        db.add(
            WorkspaceMember(
                workspace_id=workspace_id,
                user_id=user_id,
                role=role,
                source_group_id=group_id,
            )
        )
        created += 1
    if created:
        await db.flush()
    return created


async def remove_group_member_from_workspaces(
    db: AsyncSession,
    group_id: int,
    user_id: int,
) -> int:
    """Remove group-sourced workspace memberships for a user leaving a group.

    Individual memberships are never touched. Returns the number removed.
    """
    rows = (
        (
            await db.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.user_id == user_id,
                    WorkspaceMember.source_group_id == group_id,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        await db.delete(row)
    if rows:
        await db.flush()
    return len(rows)


async def share_group_with_workspace(
    db: AsyncSession,
    group_id: int,
    workspace_id: int,
    role: str,
) -> int:
    """Record a group share and expand it into member rows. Returns rows created."""
    share = WorkspaceGroup(workspace_id=workspace_id, group_id=group_id, role=role)
    db.add(share)
    await db.flush()

    members = (
        (await db.execute(select(GroupMember.user_id).where(GroupMember.group_id == group_id)))
        .scalars()
        .all()
    )
    created = 0
    for user_id in members:
        existing = await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})
        if existing is not None:
            continue
        db.add(
            WorkspaceMember(
                workspace_id=workspace_id,
                user_id=user_id,
                role=role,
                source_group_id=group_id,
            )
        )
        created += 1
    if created:
        await db.flush()
    return created


async def unshare_group_from_workspace(
    db: AsyncSession,
    group_id: int,
    workspace_id: int,
) -> int:
    """Remove a group share and all its expanded member rows in a workspace."""
    rows = (
        (
            await db.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == workspace_id,
                    WorkspaceMember.source_group_id == group_id,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        await db.delete(row)
    share = await db.get(WorkspaceGroup, {"workspace_id": workspace_id, "group_id": group_id})
    if share is not None:
        await db.delete(share)
    if rows or share is not None:
        await db.flush()
    return len(rows)
