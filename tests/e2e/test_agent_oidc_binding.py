"""Agent OIDC binding uses immutable subjects and honours disabled owners."""

from __future__ import annotations

from typing import Any

from mcp_gateway.db.models import Agent, User
from mcp_gateway.proxy.auth_strategies import OidcStrategy


class _FakeValidator:
    def __init__(self, claims: dict[str, Any]) -> None:
        self.claims = claims

    async def validate(self, token: str) -> dict[str, Any]:
        return self.claims


class _FakeDb:
    def __init__(self, owner: User) -> None:
        self.owner = owner

    async def __aenter__(self) -> _FakeDb:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, model: type, pk: int) -> User | None:
        if model is User and pk == self.owner.id:
            return self.owner
        return None


def _strategy(owner: User, claims: dict[str, Any], agent_subject: str | None = None):
    factory = lambda: _FakeDb(owner)  # noqa: E731 - intentionally simple fake
    return OidcStrategy(_FakeValidator(claims), factory), agent_subject


def _owner(*, enabled: bool = True, subject: str | None = "sub-1") -> User:
    return User(id=7, username="alice", oidc_subject=subject, enabled=enabled)


def _agent(subject: str | None = None) -> Agent:
    return Agent(
        id=3,
        name="oidc-agent",
        workspace_id=1,
        api_key_hash="x" * 64,
        key_prefix="mcpk_x",
        auth_type="oidc",
        owner_user_id=7,
        oidc_subject=subject,
    )


async def test_subject_match_is_accepted() -> None:
    strategy, _ = _strategy(_owner(), {"sub": "sub-1", "preferred_username": "someone-else"})
    assert await strategy.authenticate(_agent(), "token") is True


async def test_subject_mismatch_is_rejected_even_if_username_matches() -> None:
    strategy, _ = _strategy(_owner(), {"sub": "sub-2", "preferred_username": "alice"})
    assert await strategy.authenticate(_agent(), "token") is False


async def test_agent_subject_takes_precedence() -> None:
    strategy, _ = _strategy(_owner(), {"sub": "agent-sub"})
    assert await strategy.authenticate(_agent("agent-sub"), "token") is True


async def test_disabled_owner_is_rejected() -> None:
    strategy, _ = _strategy(_owner(enabled=False), {"sub": "sub-1"})
    assert await strategy.authenticate(_agent(), "token") is False


async def test_legacy_username_fallback_when_no_subject_is_recorded() -> None:
    strategy, _ = _strategy(_owner(subject=None), {"sub": "any", "preferred_username": "alice"})
    assert await strategy.authenticate(_agent(), "token") is True

    strategy, _ = _strategy(_owner(subject=None), {"sub": "any", "preferred_username": "bob"})
    assert await strategy.authenticate(_agent(), "token") is False
