"""Token management limits, last-used robustness and audit redaction.

Service-free: the Postgres counter and session are fakes; the policy
constants and the audit-details shape are checked statically.
"""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from mcp_gateway.api import tokens as tokens_api
from mcp_gateway.api.schemas.tokens import ApiTokenCreateIn
from mcp_gateway.auth import api_tokens as token_auth
from mcp_gateway.auth.api_tokens import authenticate_api_token, utcnow
from mcp_gateway.db.models import AdminUser, ApiToken

ROOT = Path(__file__).resolve().parents[2]


def _auth() -> SimpleNamespace:
    return SimpleNamespace(admin=SimpleNamespace(id=1), user=None, id=1)


def test_token_limits_are_the_documented_values() -> None:
    assert tokens_api.MAX_ACTIVE_TOKENS == 20
    assert tokens_api.TOKEN_MUTATION_LIMIT == 10
    assert tokens_api.TOKEN_MUTATION_WINDOW_SECONDS == 60


async def test_token_mutation_rate_limit_denies(monkeypatch) -> None:
    async def deny(factory, *, scope, key, limit, window_seconds):
        assert scope == "api_token_create"
        assert key == "admin:1"
        assert limit == tokens_api.TOKEN_MUTATION_LIMIT
        assert window_seconds == tokens_api.TOKEN_MUTATION_WINDOW_SECONDS
        return SimpleNamespace(allowed=False, retry_after_seconds=9)

    monkeypatch.setattr(tokens_api, "increment_fixed_window", deny)
    with pytest.raises(HTTPException) as excinfo:
        await tokens_api._enforce_mutation_rate_limit(object(), _auth(), "api_token_create")
    assert excinfo.value.status_code == 429
    assert excinfo.value.headers == {"Retry-After": "9"}


async def test_token_mutation_rate_limit_failure_is_fail_open(monkeypatch) -> None:
    async def boom(factory, *, scope, key, limit, window_seconds):
        raise RuntimeError("counter store down")

    monkeypatch.setattr(tokens_api, "increment_fixed_window", boom)
    # No exception: the counter is advisory, like the auth rate limiter.
    await tokens_api._enforce_mutation_rate_limit(object(), _auth(), "api_token_create")


async def test_token_mutation_rate_limit_without_store_is_noop() -> None:
    await tokens_api._enforce_mutation_rate_limit(None, _auth(), "api_token_create")


class _CountSession:
    """Minimal session answering the active-token count query."""

    def __init__(self, count: int) -> None:
        self.count = count

    async def execute(self, stmt):
        return SimpleNamespace(scalar_one=lambda: self.count)


async def test_active_token_limit_rejects_creation() -> None:
    with pytest.raises(HTTPException) as excinfo:
        await tokens_api.create_token(
            ApiTokenCreateIn(name="one-too-many"),
            auth=_auth(),  # type: ignore[arg-type]
            db=_CountSession(tokens_api.MAX_ACTIVE_TOKENS),  # type: ignore[arg-type]
            session_factory=None,
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail == "token_limit_reached"


def _token_row(*, last_used_at=None) -> ApiToken:
    now = utcnow()
    return ApiToken(
        id=3,
        admin_user_id=1,
        name="ci",
        token_hash="0" * 64,
        token_prefix="mcpapi_abcd1234",
        scopes=["read"],
        expires_at=now + timedelta(days=1),
        last_used_at=last_used_at,
        created_at=now,
        updated_at=now,
    )


class _FakeSession:
    def __init__(self, *, fail_commit: bool) -> None:
        self.calls: list[str] = []
        self.fail_commit = fail_commit

    async def get(self, model, pk):
        return AdminUser(id=1, username="root", password_hash="x")

    async def commit(self) -> None:
        self.calls.append("commit")
        if self.fail_commit:
            raise RuntimeError("write failed")

    async def rollback(self) -> None:
        self.calls.append("rollback")


async def test_last_used_write_failure_never_fails_authentication(monkeypatch) -> None:
    row = _token_row()

    async def fake_validate(db, plaintext):
        return row

    monkeypatch.setattr(token_auth, "validate_api_token", fake_validate)
    db = _FakeSession(fail_commit=True)
    principal = await authenticate_api_token(db, "mcpapi_whatever")  # type: ignore[arg-type]
    assert principal is not None
    assert principal.admin is not None and principal.admin.id == 1
    assert db.calls == ["commit", "rollback"]


async def test_last_used_write_is_throttled(monkeypatch) -> None:
    row = _token_row(last_used_at=utcnow() - timedelta(seconds=30))

    async def fake_validate(db, plaintext):
        return row

    monkeypatch.setattr(token_auth, "validate_api_token", fake_validate)
    db = _FakeSession(fail_commit=False)
    assert await authenticate_api_token(db, "mcpapi_whatever") is not None  # type: ignore[arg-type]
    assert db.calls == []


def test_token_audit_details_never_carry_plaintext_or_hash() -> None:
    """Every ``details(...)`` call in the token router uses metadata only."""
    tree = ast.parse((ROOT / "src/mcp_gateway/api/tokens.py").read_text(encoding="utf-8"))
    allowed = {
        "token_id",
        "previous_token_id",
        "token_name",
        "token_prefix",
        "scopes",
        "owner_type",
    }
    keys: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id != "details":
                continue
            for keyword in node.keywords:
                assert keyword.arg is not None
                keys.append(keyword.arg)
    assert keys, "expected audit details calls in the token router"
    assert set(keys) <= allowed
