"""Session-only API-token management (EAB-78, hub ADR 0022).

Create returns the plaintext exactly once; every read exposes metadata only
(prefix, scopes, timestamps, expiry, reminder fields). Ownership is the
authenticated session principal: an admin session owns admin tokens, an OIDC
user session owns user tokens, and another owner's token is a 404. API tokens
themselves can never reach this router: ``/api/auth`` is an always-forbidden
family for bearer auth, and ``require_session`` re-checks it.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.api.deps import get_session_factory
from mcp_gateway.api.schemas.tokens import (
    ApiTokenCreatedOut,
    ApiTokenCreateIn,
    ApiTokenOut,
    api_token_created_out,
    api_token_out,
)
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.api_tokens import (
    DEFAULT_EXPIRY_DAYS,
    display_prefix,
    generate_api_token,
    hash_api_token,
    normalize_scopes,
    utcnow,
)
from mcp_gateway.auth.dependencies import AuthenticatedUser, current_user_or_admin
from mcp_gateway.db.models import ApiToken
from mcp_gateway.db.session import get_session
from mcp_gateway.security.rate_limit import increment_fixed_window

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/tokens", tags=["api-tokens"])

MAX_ACTIVE_TOKENS = 20
TOKEN_MUTATION_LIMIT = 10
TOKEN_MUTATION_WINDOW_SECONDS = 60


async def require_session(
    auth: AuthenticatedUser = Depends(current_user_or_admin),
) -> AuthenticatedUser:
    """Token management is a session-only surface (never bearer-authenticated)."""
    if auth.is_token:
        raise HTTPException(status_code=403, detail="scope_forbidden")
    return auth


def _owner_condition(auth: AuthenticatedUser):
    if auth.admin is not None:
        return ApiToken.admin_user_id == auth.admin.id
    return ApiToken.user_id == auth.user.id  # type: ignore[union-attr]


def _owner_columns(auth: AuthenticatedUser) -> dict[str, int | None]:
    if auth.admin is not None:
        return {"admin_user_id": auth.admin.id, "user_id": None}
    return {"admin_user_id": None, "user_id": auth.user.id if auth.user else None}


def _owner_type(auth: AuthenticatedUser) -> str:
    return "admin" if auth.admin is not None else "user"


async def _enforce_mutation_rate_limit(
    factory: async_sessionmaker[AsyncSession] | None,
    auth: AuthenticatedUser,
    scope: str,
) -> None:
    """Fixed-window limit for token minting/rotation; fail open on store errors."""
    if factory is None:
        return
    try:
        decision = await increment_fixed_window(
            factory,
            scope=scope,
            key=f"{_owner_type(auth)}:{auth.id}",
            limit=TOKEN_MUTATION_LIMIT,
            window_seconds=TOKEN_MUTATION_WINDOW_SECONDS,
        )
    except Exception:  # noqa: BLE001 - fail open like the rate-limit middleware
        logger.warning("token rate-limit counter unavailable; allowing request", exc_info=True)
        return
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="rate_limit_exceeded",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )


@router.get("", response_model=list[ApiTokenOut], operation_id="listApiTokens")
async def list_tokens(
    auth: AuthenticatedUser = Depends(require_session),
    db: AsyncSession = Depends(get_session),
) -> list[ApiTokenOut]:
    """The caller's tokens, newest first; never the plaintext."""
    stmt = select(ApiToken).where(_owner_condition(auth)).order_by(ApiToken.id.desc())
    rows = (await db.execute(stmt)).scalars().all()
    return [api_token_out(row) for row in rows]


@router.post("", response_model=ApiTokenCreatedOut, status_code=201, operation_id="createApiToken")
async def create_token(
    body: ApiTokenCreateIn,
    auth: AuthenticatedUser = Depends(require_session),
    db: AsyncSession = Depends(get_session),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
) -> ApiTokenCreatedOut:
    """Create a token for the session principal; plaintext returned once."""
    await _enforce_mutation_rate_limit(session_factory, auth, "api_token_create")
    now = utcnow()
    active = (
        await db.execute(
            select(func.count())
            .select_from(ApiToken)
            .where(
                _owner_condition(auth),
                ApiToken.revoked_at.is_(None),
                ApiToken.expires_at > now,
            )
        )
    ).scalar_one()
    if active >= MAX_ACTIVE_TOKENS:
        raise HTTPException(status_code=409, detail="token_limit_reached")

    plaintext = generate_api_token()
    scopes = normalize_scopes(body.scopes)
    row = ApiToken(
        **_owner_columns(auth),
        name=body.name,
        token_hash=hash_api_token(plaintext),
        token_prefix=display_prefix(plaintext),
        scopes=scopes,
        expires_at=body.expires_at or now + timedelta(days=DEFAULT_EXPIRY_DAYS),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await record_audit(
        operation="api_token_created",
        details=details(
            token_id=row.id,
            token_name=row.name,
            token_prefix=row.token_prefix,
            scopes=row.scopes,
            owner_type=_owner_type(auth),
        ),
    )
    return api_token_created_out(row, plaintext)


@router.delete("/{token_id}", status_code=204, operation_id="revokeApiToken")
async def revoke_token(
    token_id: int,
    auth: AuthenticatedUser = Depends(require_session),
    db: AsyncSession = Depends(get_session),
) -> None:
    """Revoke one of the caller's tokens (idempotent; another owner is 404)."""
    row = (
        await db.execute(select(ApiToken).where(ApiToken.id == token_id, _owner_condition(auth)))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="API token not found")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        await db.commit()
        await record_audit(
            operation="api_token_revoked",
            details=details(
                token_id=row.id,
                token_name=row.name,
                token_prefix=row.token_prefix,
                owner_type=_owner_type(auth),
            ),
        )


@router.post(
    "/{token_id}/rotate",
    response_model=ApiTokenCreatedOut,
    operation_id="rotateApiToken",
)
async def rotate_token(
    token_id: int,
    auth: AuthenticatedUser = Depends(require_session),
    db: AsyncSession = Depends(get_session),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
) -> ApiTokenCreatedOut:
    """Atomically revoke the old token and return a new plaintext once."""
    await _enforce_mutation_rate_limit(session_factory, auth, "api_token_rotate")
    row = (
        await db.execute(select(ApiToken).where(ApiToken.id == token_id, _owner_condition(auth)))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="API token not found")
    now = utcnow()
    if row.revoked_at is not None or row.expires_at <= now:
        raise HTTPException(status_code=409, detail="token_not_active")

    plaintext = generate_api_token()
    row.revoked_at = now
    replacement = ApiToken(
        **_owner_columns(auth),
        name=row.name,
        token_hash=hash_api_token(plaintext),
        token_prefix=display_prefix(plaintext),
        scopes=list(row.scopes or ()),
        expires_at=now + timedelta(days=DEFAULT_EXPIRY_DAYS),
    )
    db.add(replacement)
    await db.commit()
    await db.refresh(replacement)
    await record_audit(
        operation="api_token_rotated",
        details=details(
            token_id=replacement.id,
            previous_token_id=row.id,
            token_name=replacement.name,
            token_prefix=replacement.token_prefix,
            scopes=replacement.scopes,
            owner_type=_owner_type(auth),
        ),
    )
    return api_token_created_out(replacement, plaintext)
