"""Agent OIDC binding: immutable subjects, per-agent minted tokens, disabled owners."""

from __future__ import annotations

from typing import Any

from mcp_gateway.auth.jwt_validator import InvalidTokenError
from mcp_gateway.auth.resource_binding import AgentTokenIssuer, derive_agent_token_key
from mcp_gateway.db.models import Agent, User
from mcp_gateway.proxy.auth_strategies import OidcStrategy

_OWNER_SUB = "sub-owner"
_AGENT_A_GUID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_AGENT_B_GUID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_GATEWAY = "https://gateway.example.com"


class _FakeValidator:
    def __init__(self, claims: dict[str, Any] | None = None, error: Exception | None = None):
        self.claims = claims or {}
        self.error = error

    async def validate(self, token: str) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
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


def _issuer(issuer: str = _GATEWAY) -> AgentTokenIssuer:
    return AgentTokenIssuer(derive_agent_token_key(b"k" * 32), issuer=issuer)


def _strategy(
    owner: User,
    claims: dict[str, Any] | None = None,
    *,
    error: Exception | None = None,
    agent_token_issuer: AgentTokenIssuer | None = None,
    gateway_base_url: str = _GATEWAY,
) -> OidcStrategy:
    factory = lambda: _FakeDb(owner)  # noqa: E731 - intentionally simple fake
    return OidcStrategy(
        _FakeValidator(claims, error),
        factory,
        gateway_base_url=gateway_base_url,
        agent_token_issuer=agent_token_issuer,
    )


def _owner(*, enabled: bool = True, subject: str | None = _OWNER_SUB) -> User:
    return User(id=7, username="alice", oidc_subject=subject, enabled=enabled)


def _agent(*, agent_id: int = 3, guid: str = _AGENT_A_GUID, subject: str | None = None) -> Agent:
    return Agent(
        id=agent_id,
        name=f"oidc-agent-{agent_id}",
        workspace_id=1,
        guid=guid,
        api_key_hash="x" * 64,
        key_prefix="mcpk_x",
        auth_type="oidc",
        owner_user_id=7,
        oidc_subject=subject,
    )


# -- upstream (legacy) token contract ---------------------------------------


async def test_subject_match_is_accepted() -> None:
    strategy = _strategy(_owner(), {"sub": _OWNER_SUB, "preferred_username": "someone-else"})
    outcome = await strategy.authenticate(_agent(), "token")
    assert outcome.ok is True and outcome.reason == "ok"


async def test_subject_mismatch_is_rejected_even_if_username_matches() -> None:
    strategy = _strategy(_owner(), {"sub": "sub-2", "preferred_username": "alice"})
    outcome = await strategy.authenticate(_agent(), "token")
    assert outcome.ok is False
    assert outcome.reason == "subject_mismatch"


async def test_agent_subject_takes_precedence() -> None:
    strategy = _strategy(_owner(), {"sub": "agent-sub"})
    assert (await strategy.authenticate(_agent(subject="agent-sub"), "token")).ok is True
    # The owner's subject no longer authenticates an agent with its own subject.
    owner_token = _strategy(_owner(), {"sub": _OWNER_SUB})
    assert (await owner_token.authenticate(_agent(subject="agent-sub"), "token")).ok is False


async def test_disabled_owner_is_rejected() -> None:
    strategy = _strategy(_owner(enabled=False), {"sub": _OWNER_SUB})
    outcome = await strategy.authenticate(_agent(), "token")
    assert outcome.ok is False
    assert outcome.reason == "owner_disabled"


async def test_legacy_username_fallback_when_no_subject_is_recorded() -> None:
    strategy = _strategy(_owner(subject=None), {"sub": "any", "preferred_username": "alice"})
    assert (await strategy.authenticate(_agent(), "token")).ok is True

    strategy = _strategy(_owner(subject=None), {"sub": "any", "preferred_username": "bob"})
    assert (await strategy.authenticate(_agent(), "token")).ok is False


async def test_audience_mismatch_reason_is_surfaced() -> None:
    strategy = _strategy(
        _owner(),
        error=InvalidTokenError("Token audience mismatch", reason="audience_mismatch"),
    )
    outcome = await strategy.authenticate(_agent(), "token")
    assert outcome.ok is False
    assert outcome.reason == "audience_mismatch"


# -- gateway-minted, resource-bound tokens ---------------------------------


def _mint(
    issuer: AgentTokenIssuer,
    *,
    resource: str,
    agent_guid: str | None = None,
    subject: str = _OWNER_SUB,
) -> str:
    return issuer.mint(subject=subject, resource=resource, agent_guid=agent_guid)


async def test_token_for_agent_a_is_denied_on_agent_b_of_same_owner() -> None:
    issuer = _issuer()
    strategy = _strategy(_owner(), agent_token_issuer=issuer, claims={"sub": _OWNER_SUB})
    token_a = _mint(
        issuer,
        resource=f"{_GATEWAY}/mcp/{_AGENT_A_GUID}",
        agent_guid=_AGENT_A_GUID,
    )
    assert (await strategy.authenticate(_agent(), token_a)).ok is True
    denied = await strategy.authenticate(_agent(agent_id=4, guid=_AGENT_B_GUID), token_a)
    assert denied.ok is False
    assert denied.reason == "resource_mismatch"


async def test_prm_root_token_keeps_owner_level_contract() -> None:
    issuer = _issuer()
    strategy = _strategy(_owner(), agent_token_issuer=issuer)
    root_token = _mint(issuer, resource=f"{_GATEWAY}/mcp")
    assert (await strategy.authenticate(_agent(), root_token)).ok is True
    assert (
        await strategy.authenticate(_agent(agent_id=4, guid=_AGENT_B_GUID), root_token)
    ).ok is True


async def test_minted_token_with_foreign_key_fails_closed() -> None:
    """A ``mcpgt_`` token is never retried as an upstream JWT."""
    attacker = _issuer(issuer=_GATEWAY)
    forged = _mint(attacker, resource=f"{_GATEWAY}/mcp/{_AGENT_A_GUID}")
    strategy = _strategy(
        _owner(),
        claims={"sub": _OWNER_SUB},  # an upstream validator would accept this
        agent_token_issuer=_issuer(issuer="https://other.example.com"),
    )
    outcome = await strategy.authenticate(_agent(), forged)
    assert outcome.ok is False
    assert outcome.reason == "agent_token_invalid"


async def test_minted_token_still_requires_identity_match() -> None:
    issuer = _issuer()
    token = _mint(issuer, resource=f"{_GATEWAY}/mcp/{_AGENT_A_GUID}", agent_guid=_AGENT_A_GUID)
    other_identity = _strategy(_owner(subject="someone-else"), agent_token_issuer=issuer)
    assert (await other_identity.authenticate(_agent(), token)).ok is False
