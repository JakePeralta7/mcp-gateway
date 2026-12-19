"""Characterization tests for the generic admin/user session lifecycle helper.

Service-free: a small fake async session stands in for SQLAlchemy, so the
admin and user twins are proven to share one implementation.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest

import mcp_gateway.auth.sessions as sessions
from mcp_gateway.auth.keys import hash_token
from mcp_gateway.auth.sessions import (
    _ADMIN_SPEC,
    _USER_SPEC,
    purge_expired_sessions,
)
from mcp_gateway.db.models import AdminUser, User

_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
_TTL_HOURS = 12


class _Result:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar_one_or_none(self) -> object:
        return self.value


class _FakeSession:
    def __init__(self, *, found: object = None, owner: object = None) -> None:
        self.found = found
        self.owner = owner
        self.added: list[Any] = []
        self.statements: list[Any] = []
        self.gets: list[tuple[object, object]] = []
        self.commits = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1

    async def execute(self, stmt: object) -> _Result:
        self.statements.append(stmt)
        return _Result(self.found)

    async def get(self, model: object, pk: object) -> object:
        self.gets.append((model, pk))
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
    return _NOW


@pytest.fixture
def purge_mock(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []

    async def _purge(db: object) -> None:
        calls.append(db)

    monkeypatch.setattr(sessions, "_maybe_purge_expired", _purge)
    return calls


async def test_create_hashes_the_token_and_commits_once(kind: _Kind, fixed_now: datetime) -> None:
    db = _FakeSession()
    owner = SimpleNamespace(id=7)

    raw = await kind.create(db, owner, "203.0.113.9", "unit-agent", ttl_hours=_TTL_HOURS)

    assert raw
    assert db.commits == 1
    assert len(db.added) == 1
    stored = db.added[0]
    assert isinstance(stored, kind.spec.model)
    assert stored.token_hash == hash_token(raw)
    assert stored.token_hash != raw
    assert getattr(stored, kind.owner_attr) == 7
    assert stored.ip == "203.0.113.9"
    assert stored.expires_at == fixed_now + timedelta(hours=_TTL_HOURS)


async def test_create_truncates_user_agent(kind: _Kind) -> None:
    owner = SimpleNamespace(id=1)

    truncated = _FakeSession()
    await kind.create(truncated, owner, None, "a" * 300, ttl_hours=_TTL_HOURS)
    assert truncated.added[0].user_agent == "a" * 255

    empty = _FakeSession()
    await kind.create(empty, owner, None, "", ttl_hours=_TTL_HOURS)
    assert empty.added[0].user_agent is None


async def test_verify_rejects_empty_token_without_querying(kind: _Kind) -> None:
    db = _FakeSession()

    assert await kind.verify(db, "") is None
    assert db.statements == []


async def test_verify_rejects_missing_revoked_and_expired(
    kind: _Kind, fixed_now: datetime, purge_mock: list[object]
) -> None:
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

    assert missing.gets == revoked.gets == expired.gets == []
    assert purge_mock == []


async def test_verify_returns_the_owner_and_purges(
    kind: _Kind, fixed_now: datetime, purge_mock: list[object]
) -> None:
    session_row = kind.spec.model(
        expires_at=fixed_now + timedelta(hours=1),
        **{kind.owner_attr: 5},
    )
    owner = SimpleNamespace(id=5)
    db = _FakeSession(found=session_row, owner=owner)

    assert await kind.verify(db, "raw-token") is owner

    assert db.gets == [(kind.owner_model, 5)]
    assert purge_mock == [db]
    assert len(db.statements) == 1
    assert kind.table in str(db.statements[0])


async def test_revoke_marks_only_an_active_session(kind: _Kind, fixed_now: datetime) -> None:
    active_row = kind.spec.model(**{kind.owner_attr: 9})
    active = _FakeSession(found=active_row)
    assert await kind.revoke(active, "raw") == 9
    assert active_row.revoked_at == fixed_now
    assert active.commits == 1

    already_row = kind.spec.model(revoked_at=fixed_now, **{kind.owner_attr: 9})
    already = _FakeSession(found=already_row)
    assert await kind.revoke(already, "raw") is None
    assert already.commits == 0

    missing = _FakeSession(found=None)
    assert await kind.revoke(missing, "raw") is None
    assert missing.commits == 0


async def test_purge_deletes_both_tables_and_commits_once() -> None:
    db = _FakeSession()

    await purge_expired_sessions(db)

    assert db.commits == 1
    assert len(db.statements) == 2
    rendered = " ".join(str(stmt) for stmt in db.statements)
    assert "admin_sessions" in rendered
    assert "user_sessions" in rendered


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
