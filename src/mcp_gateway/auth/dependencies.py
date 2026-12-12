"""FastAPI dependencies for session auth (admin + OIDC user)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.sessions import verify_admin_session, verify_user_session
from mcp_gateway.config import settings
from mcp_gateway.db.models import AdminUser, User, Workspace, WorkspaceMember
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import bind_audit_identity

WorkspaceRole = Literal["owner", "admin", "member"]

_ROLE_RANK: dict[str, int] = {"member": 0, "admin": 1, "owner": 2}


def has_role(actual: str, minimum: WorkspaceRole) -> bool:
    """Return True when ``actual`` meets or exceeds ``minimum``."""
    return _ROLE_RANK.get(actual, -1) >= _ROLE_RANK[minimum]


@dataclass
class AuthenticatedUser:
    """Either an admin or an OIDC user."""

    admin: AdminUser | None = None
    user: User | None = None

    @property
    def is_admin(self) -> bool:
        return self.admin is not None

    @property
    def id(self) -> int:
        if self.admin:
            return self.admin.id
        if self.user:
            return self.user.id
        return 0

    @property
    def username(self) -> str:
        if self.admin:
            return self.admin.username
        if self.user:
            return self.user.username
        return ""

    @property
    def role(self) -> str:
        return "admin" if self.is_admin else "user"


async def current_admin(
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> AdminUser | None:
    raw = request.cookies.get(settings.session_cookie_name)
    if not raw:
        return None
    return await verify_admin_session(db, raw)


async def current_user(
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> User | None:
    raw = request.cookies.get(settings.session_cookie_name)
    if not raw:
        return None
    return await verify_user_session(db, raw)


async def current_user_or_admin(
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> AuthenticatedUser:
    """Check for admin session first, then OIDC user session."""
    raw = request.cookies.get(settings.session_cookie_name)
    if not raw:
        raise HTTPException(status_code=401, detail="unauthenticated")

    admin = await verify_admin_session(db, raw)
    if admin is not None:
        request.state.admin_user_id = admin.id
        request.state.actor_name = admin.username
        request.state.auth_role = "admin"
        bind_audit_identity(actor_type="admin", actor_id=str(admin.id), actor_name=admin.username)
        return AuthenticatedUser(admin=admin)

    user = await verify_user_session(db, raw)
    if user is not None:
        if not user.enabled:
            raise HTTPException(status_code=403, detail="user_disabled")
        request.state.admin_user_id = user.id
        request.state.actor_name = user.username
        request.state.auth_role = "user"
        bind_audit_identity(actor_type="user", actor_id=str(user.id), actor_name=user.username)
        return AuthenticatedUser(user=user)

    raise HTTPException(status_code=401, detail="unauthenticated")


async def require_admin(
    request: Request,
    admin: AdminUser | None = Depends(current_admin),
) -> AdminUser:
    if admin is None:
        raise HTTPException(status_code=401, detail="unauthenticated")
    request.state.admin_user_id = admin.id
    request.state.actor_name = admin.username
    bind_audit_identity(actor_type="admin", actor_id=str(admin.id), actor_name=admin.username)
    return admin


async def get_user_workspaces(
    request: Request,
    db: AsyncSession = Depends(get_session),
    auth: AuthenticatedUser = Depends(current_user_or_admin),
) -> list[Workspace]:
    """Return workspaces the authenticated user has access to.

    Admins see all workspaces. OIDC users see workspaces where they are a member.
    """
    if auth.is_admin:
        stmt = select(Workspace).order_by(Workspace.name)
        return list((await db.execute(stmt)).scalars().all())

    if auth.user is None:
        return []

    stmt = (
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == auth.user.id)
        .order_by(Workspace.name)
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_workspace_membership(
    db: AsyncSession,
    workspace_id: int,
    user_id: int,
) -> WorkspaceMember | None:
    """Look up a user's membership row for a workspace."""
    return await db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})


def require_workspace_role(minimum: WorkspaceRole):
    """Build a FastAPI dependency that checks a user's role in a workspace.

    Superadmins bypass the check. OIDC users must have a membership with a role
    meeting ``minimum``. The dependency returns the ``WorkspaceMember`` row so
    callers can inspect the actual role if needed.
    """

    async def _dependency(
        workspace_id: int,
        request: Request,
        db: AsyncSession = Depends(get_session),
        auth: AuthenticatedUser = Depends(current_user_or_admin),
    ) -> WorkspaceMember | None:
        if auth.is_admin:
            return None  # admins bypass
        if auth.user is None:
            raise HTTPException(status_code=403, detail="forbidden")
        membership = await get_workspace_membership(db, workspace_id, auth.user.id)
        if membership is None or not has_role(membership.role, minimum):
            raise HTTPException(status_code=403, detail="insufficient_workspace_role")
        request.state.workspace_role = membership.role
        return membership

    return _dependency
