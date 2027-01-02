"""Characterization tests for the generic admin/user session lifecycle helper.

Service-free: a small fake async session stands in for SQLAlchemy, so the
admin and user twins are proven to share one implementation.
"""

from __future__ import annotations

import copy
import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest

import app.auth.sessions as sessions
from app.auth.keys import hash_token
from app.auth.sessions import (
    _ADMIN_SPEC,
    _USER_SPEC,
    purge_expired_sessions,
)
from app.db.models import AdminSession, AdminUser, User, UserSession

_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
_TTL_HOURS = 12


class _Result:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar_one_or_none(self) -> object:
        return self.value


class _FakeSession:
    """In-memory session store: writes/deletes stage until commit flushes them."""

    def __init__(self, *, found: object = None, owner: object = None) -> None:
        self.owner = owner
        self._staged_adds: list[Any] = []
        self._staged_deletes: list[str] = []
        self._selected: list[tuple[str, Any, Any]] = []
        self._rows: dict[str, list[Any]] = {}
        self.commits = 0
        self.selects = 0
        if found is not None:
            self.seed(found)

    def seed(self, *rows: Any) -> None:
        for row in rows:
            self._rows.setdefault(type(row).__tablename__, []).append(row)

    def stored(self, model: type[Any]) -> list[Any]:
        return list(self._rows.get(model.__tablename__, []))

    def add(self, obj: Any) -> None:
        self._staged_adds.append(obj)

    async def commit(self) -> None:
        self.commits += 1
        for table in self._staged_deletes:
            self._rows[table] = []
        deleted = set(self._staged_deletes)
        for table, original, working in self._selected:
            if table in deleted:
                continue
            rows = self._rows.get(table, [])
            for index, row in enumerate(rows):
                if row is original:
                    rows[index] = working
                    break
        for obj in self._staged_adds:
            self._rows.setdefault(type(obj).__tablename__, []).append(obj)
        self._staged_adds.clear()
        self._staged_deletes.clear()
        self._selected.clear()

    async def execute(self, stmt: Any) -> _Result:
        if getattr(stmt, "is_delete", False):
            self._staged_deletes.append(stmt.table.name)
            return _Result(None)
        self.selects += 1
        entity = stmt.column_descriptions[0]["entity"]
        rows = self._rows.get(entity.__tablename__, [])
        if not rows:
            return _Result(None)
        original = rows[0]
        working = copy.copy(original)
        self._selected.append((entity.__tablename__, original, working))
        return _Result(working)

    async def get(self, model: object, pk: object) -> object:
        return self.owner


class _Kind(NamedTuple):
    name: str
    create: Any
    verify: Any
    revoke: Any
    spec: Any
    owner_model: Any
    owner_attr: str
    table: str


_KINDS = (
    _Kind(
        "admin",
        sessions.create_admin_session,
        sessions.verify_admin_session,
        sessions.revoke_admin_session,
        _ADMIN_SPEC,
        AdminUser,
        "admin_user_id",
        "admin_sessions",
    ),
    _Kind(
        "user",
        sessions.create_user_session,
        sessions.verify_user_session,
        sessions.revoke_user_session,
        _USER_SPEC,
        User,
        "user_id",
        "user_sessions",
    ),
)


@pytest.fixture(params=_KINDS, ids=[kind.name for kind in _KINDS])
def kind(request: pytest.FixtureRequest) -> _Kind:
    return request.param


@pytest.fixture
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    monkeypatch.setattr(sessions, "_utcnow", lambda: _NOW)
    monkeypatch.setattr(sessions, "_last_purge_monotonic", None)
    return _NOW


async def test_create_hashes_the_token_and_commits_once(kind: _Kind, fixed_now: datetime) -> None:
    """Creation stores a hashed token and authenticates; fails if persistence leaks/breaks."""
    db = _FakeSession()
    owner = SimpleNamespace(id=7)
    db.owner = owner

    raw = await kind.create(db, owner, "203.0.113.9", "unit-agent", ttl_hours=_TTL_HOURS)

    assert raw
    assert db.commits == 1
    stored_rows = db.stored(kind.spec.model)
    assert len(stored_rows) == 1
    stored = stored_rows[0]
    assert stored.token_hash == hash_token(raw)
    assert stored.token_hash != raw
    assert getattr(stored, kind.owner_attr) == 7
    assert stored.ip == "203.0.113.9"
    assert stored.expires_at == fixed_now + timedelta(hours=_TTL_HOURS)
    # The committed token authenticates through the public verify path.
    assert await kind.verify(db, raw) is owner


async def test_create_truncates_user_agent(kind: _Kind) -> None:
    """User agent is bounded to 255 chars; fails if an oversized agent is stored verbatim."""
    owner = SimpleNamespace(id=1)

    truncated = _FakeSession()
    await kind.create(truncated, owner, None, "a" * 300, ttl_hours=_TTL_HOURS)
    assert truncated.stored(kind.spec.model)[0].user_agent == "a" * 255

    empty = _FakeSession()
    await kind.create(empty, owner, None, "", ttl_hours=_TTL_HOURS)
    assert empty.stored(kind.spec.model)[0].user_agent is None


async def test_verify_rejects_empty_token_without_querying(kind: _Kind) -> None:
    """Empty tokens fail closed without consuming stored sessions; fails if empty auth succeeds."""
    db = _FakeSession(found=kind.spec.model(**{kind.owner_attr: 5}))

    assert await kind.verify(db, "") is None
    assert db.selects == 0  # empty tokens fail before touching the database
    assert db.stored(kind.spec.model)


async def test_verify_rejects_missing_revoked_and_expired(kind: _Kind, fixed_now: datetime) -> None:
    """Missing, revoked and expired sessions reject; fails if any invalid state authenticates."""
    missing = _FakeSession(found=None)
    assert await kind.verify(missing, "raw") is None

    revoked_row = kind.spec.model(
        revoked_at=fixed_now,
        expires_at=fixed_now + timedelta(hours=1),
        **{kind.owner_attr: 5},
    )
    revoked = _FakeSession(found=revoked_row)
    assert await kind.verify(revoked, "raw") is None

    expired_row = kind.spec.model(
        expires_at=fixed_now - timedelta(seconds=1),
        **{kind.owner_attr: 5},
    )
    expired = _FakeSession(found=expired_row)
    assert await kind.verify(expired, "raw") is None

    assert missing.stored(kind.spec.model) == []
    assert revoked.stored(kind.spec.model) == [revoked_row]
    assert expired.stored(kind.spec.model) == [expired_row]


async def test_verify_returns_the_owner_and_purges(kind: _Kind, fixed_now: datetime) -> None:
    """Valid verify resolves the owner and triggers lazy purge; fails if purge is skipped."""
    session_row = kind.spec.model(
        expires_at=fixed_now + timedelta(hours=1),
        **{kind.owner_attr: 5},
    )
    owner = SimpleNamespace(id=5)
    db = _FakeSession(found=session_row, owner=owner)

    assert await kind.verify(db, "raw-token") is owner

    # Valid access commits the lazy purge sweep after resolving the owner.
    assert db.commits == 1
    assert db.stored(kind.spec.model) == []


async def test_revoke_marks_only_an_active_session(kind: _Kind, fixed_now: datetime) -> None:
    """Revoke only marks active sessions; fails if already-revoked or missing rows change."""
    active_row = kind.spec.model(**{kind.owner_attr: 9})
    active = _FakeSession(found=active_row)
    assert await kind.revoke(active, "raw") == 9
    assert active_row.revoked_at is None  # only the committed row reflects the revoke
    assert active.commits == 1
    committed = active.stored(kind.spec.model)
    assert len(committed) == 1
    assert committed[0] is not active_row
    assert committed[0].revoked_at == fixed_now

    already_row = kind.spec.model(revoked_at=fixed_now, **{kind.owner_attr: 9})
    already = _FakeSession(found=already_row)
    assert await kind.revoke(already, "raw") is None
    assert already.commits == 0
    assert already_row.revoked_at == fixed_now
    assert already.stored(kind.spec.model) == [already_row]

    missing = _FakeSession(found=None)
    assert await kind.revoke(missing, "raw") is None
    assert missing.commits == 0
    assert missing.stored(kind.spec.model) == []


async def test_purge_deletes_both_tables_and_commits_once() -> None:
    """Purge clears both admin and user session tables; fails if either table retains rows."""
    db = _FakeSession()
    db.seed(
        AdminSession(admin_user_id=1, token_hash="a" * 64),
        UserSession(user_id=2, token_hash="u" * 64),
    )
    assert db.stored(AdminSession) and db.stored(UserSession)

    await purge_expired_sessions(db)

    assert db.commits == 1
    assert db.stored(AdminSession) == []
    assert db.stored(UserSession) == []


def test_no_duplicated_session_bodies() -> None:
    source = inspect.getsource(sessions)
    for marker in (
        "token_hash=hash_token(",
        "expires_at=_utcnow() + timedelta(hours=ttl_hours)",
        "session.revoked_at = _utcnow()",
        "if session.expires_at < _utcnow():",
    ):
        assert source.count(marker) == 1, marker

    for wrapper, helper in (
        ("create_admin_session", "_create_session"),
        ("verify_admin_session", "_verify_session"),
        ("revoke_admin_session", "_revoke_session"),
        ("create_user_session", "_create_session"),
        ("verify_user_session", "_verify_session"),
        ("revoke_user_session", "_revoke_session"),
    ):
        assert helper in inspect.getsource(getattr(sessions, wrapper)), wrapper
