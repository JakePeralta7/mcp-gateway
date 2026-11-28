"""Admin + user authentication: bootstrap, login, logout, me, OIDC, users."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.schemas.auth import (
    AdminUserOut,
    BootstrapIn,
    BootstrapStatusOut,
    LoginIn,
    SessionUserOut,
    UserDetailOut,
    UserOut,
    UserUpdateIn,
    UserWorkspaceMembership,
)
from mcp_gateway.auth.dependencies import AuthenticatedUser, current_user_or_admin, require_admin
from mcp_gateway.auth.passwords import hash_password, verify_password
from mcp_gateway.auth.sessions import (
    create_admin_session,
    revoke_admin_session,
    revoke_all_user_sessions,
    revoke_user_session,
)
from mcp_gateway.config import settings
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db.models import AdminUser, User, Workspace, WorkspaceMember
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import AuditContext, details, record_audit
from mcp_gateway.security.client_ip import client_ip_from_request

router = APIRouter(prefix="/api", tags=["admin-auth"])

# First-admin creation must be atomic: two concurrent /api/admin/bootstrap
# requests must never both create an admin. A transaction-scoped advisory lock
# works across every replica without needing a singleton row in Postgres.
_BOOTSTRAP_LOCK_KEY = 0x4D43505F424F4F54  # "MCP_BOOT" (fits in int64)


def _set_session_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        raw_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure_effective,
        samesite="strict",
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        "",
        max_age=0,
        httponly=True,
        secure=settings.session_cookie_secure_effective,
        samesite="strict",
        path="/",
    )


def _setup_completed() -> bool:
    store = ConfigStore.instance()
    return bool(store.get("setup_completed", False)) if store.loaded else False


@router.get("/admin/bootstrap-status", response_model=BootstrapStatusOut)
async def bootstrap_status(db: AsyncSession = Depends(get_session)) -> BootstrapStatusOut:
    count = (await db.execute(select(func.count(AdminUser.id)))).scalar_one()
    return BootstrapStatusOut(needs_bootstrap=count == 0, setup_completed=_setup_completed())


@router.post("/admin/bootstrap", status_code=201)
async def bootstrap(
    body: BootstrapIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_session),
) -> AdminUserOut:
    # Serialize the check-then-insert across replicas. The lock is released by
    # the transaction rollback when we raise 409, and by commit on success.
    async with db.begin():
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": _BOOTSTRAP_LOCK_KEY}
        )
        count = (await db.execute(select(func.count(AdminUser.id)))).scalar_one()
        if count > 0:
            raise HTTPException(status_code=409, detail="already_bootstrapped")

        user = AdminUser(username=body.username, password_hash=hash_password(body.password))
        db.add(user)
        await db.flush()
        await db.refresh(user)

    # Issue a session so the setup wizard can continue as admin without an
    # extra login round-trip.
    raw = await create_admin_session(
        db,
        user,
        ip=client_ip_from_request(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(response, raw)

    await record_audit(
        ctx=AuditContext.from_request(
            request,
            actor_type="system",
            actor_id=None,
        ),
        operation="admin_bootstrapped",
        details=details(username=user.username),
    )
    return AdminUserOut.model_validate(user)


@router.post("/auth/login", status_code=204)
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_session),
) -> Response:
    user = (
        await db.execute(select(AdminUser).where(AdminUser.username == body.login))
    ).scalar_one_or_none()
    if user is None or not verify_password(user.password_hash, body.password):
        await record_audit(
            ctx=AuditContext.from_request(
                request,
                actor_type="admin",
                actor_id=None,
            ),
            operation="admin_login_failed",
            status="error",
            reason="invalid_credentials",
            details=details(username=body.login),
        )
        raise HTTPException(status_code=401, detail="invalid_credentials")

    raw = await create_admin_session(
        db,
        user,
        ip=client_ip_from_request(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(response, raw)
    response.status_code = 204

    await record_audit(
        ctx=AuditContext.from_request(
            request,
            actor_type="admin",
            actor_id=str(user.id),
        ),
        operation="admin_login",
        details=details(username=user.username),
    )
    return response


@router.post("/auth/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_session),
) -> Response:
    raw = request.cookies.get(settings.session_cookie_name)
    admin_user_id: int | None = None
    user_id: int | None = None
    actor_name: str | None = None
    if raw:
        admin_user_id = await revoke_admin_session(db, raw)
        if admin_user_id is not None:
            admin = await db.get(AdminUser, admin_user_id)
            actor_name = admin.username if admin is not None else None
        else:
            user_id = await revoke_user_session(db, raw)
            if user_id is not None:
                user = await db.get(User, user_id)
                actor_name = user.username if user is not None else None
    _clear_session_cookie(response)

    if user_id is not None:
        actor_type = "user"
        actor_id: int | None = user_id
        operation = "user_logout"
    else:
        # Preserve the original semantics for admin/no-session logouts.
        actor_type = "admin"
        actor_id = admin_user_id
        operation = "admin_logout"

    await record_audit(
        ctx=AuditContext.from_request(
            request,
            actor_type=actor_type,
            actor_id=str(actor_id) if actor_id is not None else None,
            actor_name=actor_name,
        ),
        operation=operation,
    )
    response.status_code = 204
    return response


@router.get("/me", response_model=SessionUserOut)
async def me(
    auth: AuthenticatedUser = Depends(current_user_or_admin),
    db: AsyncSession = Depends(get_session),
) -> SessionUserOut:
    if auth.is_admin and auth.admin is not None:
        return SessionUserOut(
            id=auth.admin.id,
            username=auth.admin.username,
            role="admin",
            created_at=auth.admin.created_at,
        )
    if auth.user is not None:
        stmt = (
            select(
                WorkspaceMember.workspace_id,
                Workspace.name.label("workspace_name"),
                Workspace.slug.label("workspace_slug"),
                WorkspaceMember.role,
            )
            .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
            .where(WorkspaceMember.user_id == auth.user.id)
        )
        memberships = [
            UserWorkspaceMembership(
                workspace_id=row.workspace_id,
                workspace_name=row.workspace_name,
                workspace_slug=row.workspace_slug,
                role=row.role,
            )
            for row in (await db.execute(stmt)).all()
        ]
        return SessionUserOut(
            id=auth.user.id,
            username=auth.user.username,
            role="user",
            display_name=auth.user.display_name,
            email=auth.user.email,
            created_at=auth.user.created_at,
            workspaces=memberships,
        )
    raise HTTPException(status_code=401, detail="unauthenticated")


@router.get("/admin/users", response_model=list[UserOut], dependencies=[Depends(require_admin)])
async def list_users(
    enabled: bool | None = None,
    db: AsyncSession = Depends(get_session),
) -> list[UserOut]:
    stmt = select(User)
    if enabled is not None:
        stmt = stmt.where(User.enabled == enabled)
    users = (await db.execute(stmt.order_by(User.username))).scalars().all()

    # One grouped query for workspace counts instead of N+1 lookups.
    counts = {
        uid: count
        for uid, count in (
            await db.execute(
                select(WorkspaceMember.user_id, func.count())
                .group_by(WorkspaceMember.user_id)
            )
        ).all()
    }
    return [
        UserOut(
            id=u.id,
            username=u.username,
            display_name=u.display_name,
            email=u.email,
            enabled=u.enabled,
            created_at=u.created_at,
            workspace_count=counts.get(u.id, 0),
        )
        for u in users
    ]


@router.get(
    "/admin/users/{user_id}",
    response_model=UserDetailOut,
    dependencies=[Depends(require_admin)],
)
async def get_user(
    user_id: int,
    db: AsyncSession = Depends(get_session),
) -> UserDetailOut:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")

    memberships = await _user_memberships(db, user_id)
    return UserDetailOut(
        id=user.id,
        username=user.username,
        oidc_subject=user.oidc_subject,
        display_name=user.display_name,
        email=user.email,
        enabled=user.enabled,
        created_at=user.created_at,
        updated_at=user.updated_at,
        workspaces=memberships,
    )


@router.patch(
    "/admin/users/{user_id}",
    response_model=UserDetailOut,
    dependencies=[Depends(require_admin)],
)
async def update_user(
    user_id: int,
    body: UserUpdateIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> UserDetailOut:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")

    changed = body.model_dump(exclude_unset=True)
    previous_enabled = user.enabled
    for key, value in changed.items():
        setattr(user, key, value)
    await db.commit()
    await db.refresh(user)

    # Disabling a user revokes all their active sessions so the change takes
    # effect immediately rather than when the old session expires.
    if previous_enabled and not user.enabled:
        await revoke_all_user_sessions(db, user.id)

    await record_audit(
        ctx=AuditContext.from_request(
            request,
            actor_type="admin",
            actor_id=str(request.state.admin_user_id),
        ),
        operation="user_updated",
        details=details(user_id=user.id, username=user.username, **changed),
    )
    return UserDetailOut(
        id=user.id,
        username=user.username,
        oidc_subject=user.oidc_subject,
        display_name=user.display_name,
        email=user.email,
        enabled=user.enabled,
        created_at=user.created_at,
        updated_at=user.updated_at,
        workspaces=await _user_memberships(db, user.id),
    )


@router.delete("/admin/users/{user_id}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_user(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")

    username = user.username
    await db.delete(user)
    await db.commit()

    await record_audit(
        ctx=AuditContext.from_request(
            request,
            actor_type="admin",
            actor_id=str(request.state.admin_user_id),
        ),
        operation="user_deleted",
        details=details(user_id=user_id, username=username),
    )


@router.get(
    "/admin/users/{user_id}/workspaces",
    response_model=list[UserWorkspaceMembership],
    dependencies=[Depends(require_admin)],
)
async def list_user_workspaces(
    user_id: int,
    db: AsyncSession = Depends(get_session),
) -> list[UserWorkspaceMembership]:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return await _user_memberships(db, user_id)


async def _user_memberships(db: AsyncSession, user_id: int) -> list[UserWorkspaceMembership]:
    stmt = (
        select(
            WorkspaceMember.workspace_id,
            Workspace.name.label("workspace_name"),
            Workspace.slug.label("workspace_slug"),
            WorkspaceMember.role,
        )
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(Workspace.name)
    )
    return [
        UserWorkspaceMembership(
            workspace_id=row.workspace_id,
            workspace_name=row.workspace_name,
            workspace_slug=row.workspace_slug,
            role=row.role,
        )
        for row in (await db.execute(stmt)).all()
    ]
