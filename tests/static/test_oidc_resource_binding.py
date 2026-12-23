"""Service-free tests for RFC 8707 resource policy, minted agent tokens, self-check."""

from __future__ import annotations

import pytest

from mcp_gateway.auth.oidc_discovery import OidcDiscoveryDoc
from mcp_gateway.auth.oidc_selfcheck import collect_oidc_warnings
from mcp_gateway.auth.registry import effective_oidc_audiences
from mcp_gateway.auth.resource_binding import (
    AGENT_TOKEN_PREFIX,
    AgentTokenError,
    AgentTokenIssuer,
    ResourceError,
    ResourcePolicy,
    audience_values,
    derive_agent_token_key,
    normalize_resource,
)

_BASE = "https://gateway.example.com"
_GUID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _policy() -> ResourcePolicy:
    return ResourcePolicy(_BASE)


# -- resource policy --------------------------------------------------------


def test_effective_audiences_include_client_id_only_in_facade_mode() -> None:
    assert effective_oidc_audiences("mcp-gateway", "client-1", facade_enabled=True) == (
        "mcp-gateway",
        "client-1",
    )
    assert effective_oidc_audiences("mcp-gateway", "client-1", facade_enabled=False) == (
        "mcp-gateway",
    )
    # Empty configured audience still derives the client id in facade mode.
    assert effective_oidc_audiences("", "client-1", facade_enabled=True) == ("client-1",)
    # No duplicates when the operator already set the client id.
    assert effective_oidc_audiences("client-1", "client-1", facade_enabled=True) == ("client-1",)
    assert effective_oidc_audiences("", "", facade_enabled=True) == ()


def test_classifies_prm_and_agent_resources() -> None:
    policy = _policy()
    assert policy.prm_resource == f"{_BASE}/mcp"
    assert policy.classify(f"{_BASE}/mcp") == ("prm", None)
    assert policy.classify(f"{_BASE}/mcp/") == ("prm", None)
    assert policy.classify(f"{_BASE}/mcp/{_GUID}") == ("agent", _GUID)
    assert policy.classify(f"{_BASE}/mcp/{_GUID}/") == ("agent", _GUID)
    # A default port is equivalent to no port.
    assert policy.classify("https://gateway.example.com:443/mcp") == ("prm", None)
    assert policy.agent_guid(f"{_BASE}/mcp/{_GUID}") == _GUID
    assert policy.agent_guid(f"{_BASE}/mcp") is None


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.example.com/mcp",
        f"{_BASE}/other",
        f"{_BASE}/mcp/{_GUID}/tools",
        f"{_BASE}/mcp?next=https://evil.example.com",
        f"{_BASE}/mcp/{_GUID}#fragment",
        "https://user:pass@gateway.example.com/mcp",
        "/mcp",
        "",
    ],
)
def test_rejects_unserved_resources(value: str) -> None:
    with pytest.raises(ResourceError):
        _policy().classify(value)


def test_select_absent_duplicates_and_multiple() -> None:
    policy = _policy()
    assert policy.select([]) is None
    assert policy.select([f"{_BASE}/mcp/{_GUID}", f"{_BASE}/mcp/{_GUID}/"]) == (
        f"{_BASE}/mcp/{_GUID}"
    )
    with pytest.raises(ResourceError, match="multiple"):
        policy.select([f"{_BASE}/mcp", f"{_BASE}/mcp/{_GUID}"])
    with pytest.raises(ResourceError):
        policy.select([""])


# -- minted agent tokens ----------------------------------------------------


def _issuer(issuer: str = _BASE, key: bytes = b"k" * 32) -> AgentTokenIssuer:
    return AgentTokenIssuer(derive_agent_token_key(key), issuer=issuer)


def test_minted_token_roundtrip_carries_resource_and_agent() -> None:
    issuer = _issuer()
    token = issuer.mint(
        subject="sub-owner",
        resource=f"{_BASE}/mcp/{_GUID}",
        agent_guid=_GUID,
        now=1_000,
    )
    assert token.startswith(AGENT_TOKEN_PREFIX)
    claims = issuer.validate(token, now=1_001)
    assert claims["sub"] == "sub-owner"
    assert claims["aud"] == f"{_BASE}/mcp/{_GUID}"
    assert claims["agent"] == _GUID
    assert claims["iss"] == _BASE
    assert claims["exp"] > 1_001


def test_minted_token_expiry_is_capped_by_upstream() -> None:
    issuer = _issuer()
    token = issuer.mint(subject="s", resource=f"{_BASE}/mcp", upstream_expires_at=1_030, now=1_000)
    assert issuer.validate(token, now=1_020)["exp"] == 1_030


@pytest.mark.parametrize(
    "mutate",
    [
        lambda token: token[:-4] + "AAAA",
        lambda token: token.replace(AGENT_TOKEN_PREFIX, "mcpk_"),
        lambda token: AGENT_TOKEN_PREFIX + "not-a-jwt",
    ],
)
def test_tampered_or_foreign_token_is_rejected(mutate) -> None:
    issuer = _issuer()
    token = issuer.mint(subject="s", resource=f"{_BASE}/mcp")
    with pytest.raises(AgentTokenError):
        issuer.validate(mutate(token))


def test_token_from_another_key_or_issuer_is_rejected() -> None:
    token = _issuer().mint(subject="s", resource=f"{_BASE}/mcp")
    with pytest.raises(AgentTokenError):
        _issuer(key=b"z" * 32).validate(token)
    with pytest.raises(AgentTokenError):
        _issuer(issuer="https://other.example.com").validate(token)


def test_expired_token_is_rejected() -> None:
    issuer = _issuer()
    token = issuer.mint(subject="s", resource=f"{_BASE}/mcp", now=1_000)
    with pytest.raises(AgentTokenError, match="expired"):
        issuer.validate(token, now=1_000 + 3_601 + 61)


def test_audience_normalization() -> None:
    assert audience_values({"aud": "https://a.example/mcp/"}) == ["https://a.example/mcp"]
    assert audience_values({"aud": ["a", 1, "b"]}) == ["a", "b"]
    assert audience_values({}) == []
    assert normalize_resource(" https://a.example/mcp// ") == "https://a.example/mcp"


# -- startup self-check -----------------------------------------------------


class _StubDiscovery:
    def __init__(self, doc: OidcDiscoveryDoc | None = None, error: Exception | None = None):
        self.doc = doc
        self.error = error

    async def get(self, *, force: bool = False) -> OidcDiscoveryDoc:
        if self.error is not None:
            raise self.error
        assert self.doc is not None
        return self.doc


def _doc(metadata: dict, issuer: str = _BASE) -> OidcDiscoveryDoc:
    base = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/authorize",
        "token_endpoint": f"{issuer}/token",
        "jwks_uri": f"{issuer}/jwks",
    }
    return OidcDiscoveryDoc(
        issuer=issuer,
        authorization_endpoint=f"{issuer}/authorize",
        token_endpoint=f"{issuer}/token",
        jwks_uri=f"{issuer}/jwks",
        metadata={**base, **metadata},
    )


async def _warnings(doc: OidcDiscoveryDoc, **overrides):
    kwargs = {
        "discovery": _StubDiscovery(doc),
        "issuer_url": _BASE,
        "client_id": "gateway-client",
        "audiences": ("gateway-client",),
        "requested_scopes": ("openid", "profile", "email"),
        "facade_enabled": True,
        "client_secret_configured": False,
    }
    kwargs.update(overrides)
    return await collect_oidc_warnings(**kwargs)


async def test_self_check_clean_configuration_has_no_warnings() -> None:
    warnings = await _warnings(
        _doc(
            {
                "scopes_supported": ["openid", "profile", "email"],
                "token_endpoint_auth_methods_supported": ["client_secret_post"],
            }
        )
    )
    assert warnings == []


async def test_self_check_flags_issuer_mismatch() -> None:
    warnings = await _warnings(_doc({}, issuer="https://other.example.com"))
    assert any("issuer" in warning and "does not match" in warning for warning in warnings)


async def test_self_check_flags_legacy_default_audience() -> None:
    warnings = await _warnings(_doc({}), audiences=("mcp-gateway", "gateway-client"))
    assert any("legacy default" in warning for warning in warnings)


async def test_self_check_flags_missing_scopes_and_auth_method() -> None:
    warnings = await _warnings(
        _doc(
            {
                "scopes_supported": ["openid"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic"],
            }
        ),
        client_secret_configured=True,
    )
    assert any("'profile'" in warning for warning in warnings)
    assert any("'email'" in warning for warning in warnings)
    assert any("client_secret_post" in warning for warning in warnings)


async def test_self_check_reports_discovery_failure_without_raising() -> None:
    warnings = await _warnings(
        _doc({}), discovery=_StubDiscovery(error=RuntimeError("connection refused"))
    )
    assert len(warnings) == 1
    assert "could not load discovery" in warnings[0]
