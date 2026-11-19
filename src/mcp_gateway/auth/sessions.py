"""Session lifecycle: issue, verify, revoke.

Sessions are random tokens stored only as SHA-256 digests, with an expiry and
an optional revocation timestamp. Mirroring the Pronaos pattern: httpOnly
cookie on the client, DB-backed sessions on the server.

Supports both admin (AdminSession) and user (UserSession) sessions.
"""

import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.keys import hash_token
from mcp_gateway.config import settings
from mcp_gateway.db.models import AdminSession, AdminUser, User, UserSession


def _utcnow() -> datetime:
    return datetime.now(UTC)


# Expired/revoked sessions are purged lazily on access, throttled so a busy
# gateway still only sweeps every few minutes (M3).
_PURGE_INTERVAL_SECONDS = 300.0
_last_purge_monotonic: float | None = None


def issue_session_token() -> str:
    import secrets

    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------------------
# Admin sessions
# ---------------------------------------------------------------------------


async def create_admin_session(
    db: AsyncSession,
    admin_user: AdminUser,
    ip: str | None,
    user_agent: str | None,
) -> str:
    raw = issue_session_token()
    session = AdminSession(
        token_hash=hash_token(raw),
        admin_user_id=admin_user.id,
        ip=ip,
        user_agent=(user_agent or "")[:255] or None,
        expires_at=_utcnow() + timedelta(hours=settings.session_ttl_hours),
    )
    db.add(session)
    await db.commit()
    return raw


async def verify_admin_session(db: AsyncSession, raw_token: str) -> AdminUser | None:
    if not raw_token:
        return None
    session = (
        await db.execute(
            select(AdminSession).where(AdminSession.token_hash == hash_token(raw_token))
        )
    ).scalar_one_or_none()
    if session is None:
        return None
    if session.revoked_at is not None:
        return None
    if session.expires_at < _utcnow():
        return None
    user = await db.get(AdminUser, session.admin_user_id)
    await _maybe_purge_expired(db)
    return user


async def revoke_admin_session(db: AsyncSession, raw_token: str) -> int | None:
    """Revoke a session; returns the owning admin's id when it was active."""
    session = (
        await db.execute(
            select(AdminSession).where(AdminSession.token_hash == hash_token(raw_token))
        )
    ).scalar_one_or_none()
    if session is not None and session.revoked_at is None:
        admin_user_id = session.admin_user_id
        session.revoked_at = _utcnow()
        await db.commit()
        return admin_user_id
    return None


# ---------------------------------------------------------------------------
# User sessions (OIDC web UI users)
# ---------------------------------------------------------------------------


async def create_user_session(
    db: AsyncSession,
    user: User,
    ip: str | None,
    user_agent: str | None,
) -> str:
    raw = issue_session_token()
    session = UserSession(
        token_hash=hash_token(raw),
        user_id=user.id,
        ip=ip,
        user_agent=(user_agent or "")[:255] or None,
        expires_at=_utcnow() + timedelta(hours=settings.session_ttl_hours),
    )
    db.add(session)
    await db.commit()
    return raw


async def verify_user_session(db: AsyncSession, raw_token: str) -> User | None:
    if not raw_token:
        return None
    session = (
        await db.execute(
            select(UserSession).where(UserSession.token_hash == hash_token(raw_token))
        )
    ).scalar_one_or_none()
    if session is None:
        return None
    if session.revoked_at is not None:
        return None
    if session.expires_at < _utcnow():
        return None
    user = await db.get(User, session.user_id)
    await _maybe_purge_expired(db)
    return user


async def revoke_user_session(db: AsyncSession, raw_token: str) -> int | None:
    """Revoke a session; returns the owning user's id when it was active."""
    session = (
        await db.execute(
            select(UserSession).where(UserSession.token_hash == hash_token(raw_token))
        )
    ).scalar_one_or_none()
    if session is not None and session.revoked_at is None:
        user_id = session.user_id
        session.revoked_at = _utcnow()
        await db.commit()
        return user_id
    return None


async def revoke_all_user_sessions(db: AsyncSession, user_id: int) -> None:
    await db.execute(
        delete(UserSession).where(UserSession.user_id == user_id)
    )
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
    now = time.monotonic()
    if _last_purge_monotonic is not None and now - _last_purge_monotonic < _PURGE_INTERVAL_SECONDS:
        return
    _last_purge_monotonic = now
    await purge_expired_sessions(db)


# Keep old names as aliases for backward compatibility
create_session = create_admin_session
verify_session = verify_admin_session
revoke_session = revoke_admin_session
