"""Session lifecycle: issue, verify, revoke.

Sessions are random tokens stored only as SHA-256 digests, with an expiry and
an optional revocation timestamp. Mirroring the Pronaos pattern: httpOnly
cookie on the client, DB-backed sessions on the server.

Supports both admin (AdminSession) and user (UserSession) sessions through one
parameterized implementation; the public wrappers differ only in their spec.
"""

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from quoin_auth import hash_session_token as hash_token
from quoin_auth import new_session_token
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminSession, AdminUser, User, UserSession


def _utcnow() -> datetime:
    return datetime.now(UTC)


# Expired/revoked sessions are purged lazily on access, throttled so a busy
# gateway still only sweeps every few minutes (M3).
_PURGE_INTERVAL_SECONDS = 300.0
_last_purge_monotonic: float | None = None
_monotonic = time.monotonic


def issue_session_token() -> str:
    return new_session_token()


@dataclass(frozen=True)
class _SessionSpec:
    """What distinguishes an admin session from a user session."""

    model: type[Any]
    owner_model: type[Any]
    owner_attr: str


_ADMIN_SPEC = _SessionSpec(AdminSession, AdminUser, "admin_user_id")
_USER_SPEC = _SessionSpec(UserSession, User, "user_id")


async def _create_session(
    db: AsyncSession,
    spec: _SessionSpec,
    *,
    owner_id: int,
    ip: str | None,
    user_agent: str | None,
    ttl_hours: int,
) -> str:
    raw = issue_session_token()
    session = spec.model(
        token_hash=hash_token(raw),
        ip=ip,
        user_agent=(user_agent or "")[:255] or None,
        expires_at=_utcnow() + timedelta(hours=ttl_hours),
        **{spec.owner_attr: owner_id},
    )
    db.add(session)
    await db.commit()
    return raw


async def _find_session(db: AsyncSession, spec: _SessionSpec, raw_token: str) -> Any | None:
    stmt = select(spec.model).where(spec.model.token_hash == hash_token(raw_token))
    return (await db.execute(stmt)).scalar_one_or_none()


async def _verify_session(db: AsyncSession, spec: _SessionSpec, raw_token: str) -> Any | None:
    if not raw_token:
        return None
    session = await _find_session(db, spec, raw_token)
    if session is None:
        return None
    if session.revoked_at is not None:
        return None
    if session.expires_at < _utcnow():
        return None
    owner = await db.get(spec.owner_model, getattr(session, spec.owner_attr))
    await _maybe_purge_expired(db)
    return owner


async def _revoke_session(db: AsyncSession, spec: _SessionSpec, raw_token: str) -> int | None:
    session = await _find_session(db, spec, raw_token)
    if session is not None and session.revoked_at is None:
        owner_id: int = getattr(session, spec.owner_attr)
        session.revoked_at = _utcnow()
        await db.commit()
        return owner_id
    return None


# ---------------------------------------------------------------------------
# Admin sessions
# ---------------------------------------------------------------------------


async def create_admin_session(
    db: AsyncSession,
    admin_user: AdminUser,
    ip: str | None,
    user_agent: str | None,
    *,
    ttl_hours: int,
) -> str:
    return await _create_session(
        db, _ADMIN_SPEC, owner_id=admin_user.id, ip=ip, user_agent=user_agent, ttl_hours=ttl_hours
    )


async def verify_admin_session(db: AsyncSession, raw_token: str) -> AdminUser | None:
    return await _verify_session(db, _ADMIN_SPEC, raw_token)


async def revoke_admin_session(db: AsyncSession, raw_token: str) -> int | None:
    """Revoke a session; returns the owning admin's id when it was active."""
    return await _revoke_session(db, _ADMIN_SPEC, raw_token)


# ---------------------------------------------------------------------------
# User sessions (OIDC web UI users)
# ---------------------------------------------------------------------------


async def create_user_session(
    db: AsyncSession,
    user: User,
    ip: str | None,
    user_agent: str | None,
    *,
    ttl_hours: int,
) -> str:
    return await _create_session(
        db, _USER_SPEC, owner_id=user.id, ip=ip, user_agent=user_agent, ttl_hours=ttl_hours
    )


async def verify_user_session(db: AsyncSession, raw_token: str) -> User | None:
    return await _verify_session(db, _USER_SPEC, raw_token)


async def revoke_user_session(db: AsyncSession, raw_token: str) -> int | None:
    """Revoke a session; returns the owning user's id when it was active."""
    return await _revoke_session(db, _USER_SPEC, raw_token)


async def revoke_all_user_sessions(db: AsyncSession, user_id: int) -> None:
    await db.execute(delete(UserSession).where(UserSession.user_id == user_id))
    await db.commit()


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


async def purge_expired_sessions(db: AsyncSession) -> None:
    await db.execute(
        delete(AdminSession).where(
            (AdminSession.expires_at < _utcnow()) | (AdminSession.revoked_at.is_not(None))
        )
    )
    await db.execute(
        delete(UserSession).where(
            (UserSession.expires_at < _utcnow()) | (UserSession.revoked_at.is_not(None))
        )
    )
    await db.commit()


async def _maybe_purge_expired(db: AsyncSession) -> None:
    """Purge expired sessions at most once per ``_PURGE_INTERVAL_SECONDS``."""
    global _last_purge_monotonic
    now = _monotonic()
    if _last_purge_monotonic is not None and now - _last_purge_monotonic < _PURGE_INTERVAL_SECONDS:
        return
    _last_purge_monotonic = now
    await purge_expired_sessions(db)


# Keep old names as aliases for backward compatibility
create_session = create_admin_session
verify_session = verify_admin_session
revoke_session = revoke_admin_session
