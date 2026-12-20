"""FastAPI dependencies for REST auth (session cookie or API bearer token).

CSRF on cookie-authenticated mutations is enforced earlier, by the
CsrfMiddleware (double-submit, D6); these dependencies resolve the ambient
credential to a principal. An ``Authorization: Bearer`` header takes the API
token path exclusively: an invalid, expired or revoked token is the uniform
401 and never falls back to the session cookie (hub ADR 0022). Valid tokens
are refused on the token-forbidden families, user-owned tokens are refused on
``/api/admin/*``, and the operation's committed read/write scope is enforced
here -- the server-side authorization boundary; MCP tool annotations are only
defense in depth.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.deps import get_auth_runtime
from mcp_gateway.audit.record import bind_audit_identity
from mcp_gateway.auth.api_tokens import (
    TokenPrincipal,
    authenticate_api_token,
    bearer_plaintext,
    is_token_forbidden,
    is_user_forbidden_path,
)
from mcp_gateway.auth.runtime import AuthRuntime
from mcp_gateway.auth.sessions import verify_admin_session, verify_user_session
from mcp_gateway.auth.token_scopes import required_scope
from mcp_gateway.db.models import AdminUser, User, WorkspaceMember
from mcp_gateway.db.session import get_session

WorkspaceRole = Literal["owner", "admin", "member"]

_ROLE_RANK: dict[str, int] = {"member": 0, "admin": 1, "owner": 2}


def has_role(actual: str, minimum: WorkspaceRole) -> bool:
    """Return True when ``actual`` meets or exceeds ``minimum``."""
    return _ROLE_RANK.get(actual, -1) >= _ROLE_RANK[minimum]


def _unauthorized() -> HTTPException:
    """One uniform 401 for unknown, expired, revoked and malformed credentials."""
    return HTTPException(
        status_code=401,
        detail="unauthenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


@dataclass
class AuthenticatedUser:
    """A resolved REST principal: admin or OIDC user, session or API token."""

    admin: AdminUser | None = None
    user: User | None = None
    auth_method: Literal["session", "token"] = "session"
    token_id: int | None = None
    token_name: str | None = None
    token_prefix: str | None = None
    token_scopes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_admin(self) -> bool:
        return self.admin is not None

    @property
    def is_token(self) -> bool:
        return self.auth_method == "token"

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


def _authorization_present(request: Request) -> bool:
    return any(key.lower() == "authorization" for key in request.headers)


def _principal_identity(principal: TokenPrincipal) -> tuple[str, str, str]:
    return principal.principal_type, str(principal.principal_id), principal.username


async def _resolve_bearer(request: Request, db: AsyncSession) -> AuthenticatedUser | None:
    """Resolve a Bearer credential, or None when the request carries none.

    Any Authorization header that is not a usable bearer credential is a 401
    (never a cookie fallback). A validated token is cached on request.state so
    the CSRF middleware, ``require_admin`` and ``current_user_or_admin`` all
    agree on one DB answer.

    The CSRF middleware may already have validated the same bearer in its own
    short-lived session. There is no cache shared across those ASGI layers, so
    a bearer request costs at most two indexed hash lookups; that bounded cost
    is accepted rather than caching a detached ORM row across sessions.
    """
    raw = bearer_plaintext(request.headers)
    if raw is None:
        if _authorization_present(request):
            raise _unauthorized()
        return None
    cached = getattr(request.state, "api_token_auth", None)
    if isinstance(cached, AuthenticatedUser):
        return cached
    principal = await authenticate_api_token(db, raw)
    if principal is None:
        raise _unauthorized()
    # Marked before the policy checks: a refused token request is still
    # token-authenticated and must stay uncacheable (hub ADR 0022).
    request.state.auth_method = "token"
    path = request.url.path
    if is_token_forbidden(request.method, path) or (
        not principal.is_admin and is_user_forbidden_path(path)
    ):
        raise HTTPException(status_code=403, detail="scope_forbidden")
    route = request.scope.get("route")
    path_template = getattr(route, "path_format", None) or path
    needed = required_scope(request.method, path_template)
    if not principal.allows(needed):
        raise HTTPException(status_code=403, detail="insufficient_scope")

    request.state.api_token_id = principal.token_id
    request.state.api_token_prefix = principal.prefix
    request.state.token_scopes = principal.scopes
    actor_type, actor_id, actor_name = _principal_identity(principal)
    bind_audit_identity(actor_type=actor_type, actor_id=actor_id, actor_name=actor_name)
    auth = AuthenticatedUser(
        admin=principal.admin,
        user=principal.user,
        auth_method="token",
        token_id=principal.token_id,
        token_name=principal.name,
        token_prefix=principal.prefix,
        token_scopes=principal.scopes,
    )
    request.state.api_token_auth = auth
    return auth


async def current_admin(
    request: Request,
    db: AsyncSession = Depends(get_session),
    runtime: AuthRuntime = Depends(get_auth_runtime),
) -> AdminUser | None:
    bearer = await _resolve_bearer(request, db)
    if bearer is not None:
        if bearer.admin is None:
            raise HTTPException(status_code=403, detail="scope_forbidden")
        return bearer.admin
    raw = request.cookies.get(runtime.session_cookie_name)
    if not raw:
        return None
    return await verify_admin_session(db, raw)


async def current_user_or_admin(
    request: Request,
    db: AsyncSession = Depends(get_session),
    runtime: AuthRuntime = Depends(get_auth_runtime),
) -> AuthenticatedUser:
    """Bearer token first, then admin session, then OIDC user session."""
    bearer = await _resolve_bearer(request, db)
    if bearer is not None:
        return bearer

    raw = request.cookies.get(runtime.session_cookie_name)
    if not raw:
        raise _unauthorized()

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

    raise _unauthorized()


async def require_admin(
    request: Request,
    admin: AdminUser | None = Depends(current_admin),
) -> AdminUser:
    if admin is None:
        raise _unauthorized()
    request.state.admin_user_id = admin.id
    request.state.actor_name = admin.username
    bind_audit_identity(actor_type="admin", actor_id=str(admin.id), actor_name=admin.username)
    return admin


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
