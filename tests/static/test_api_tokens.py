"""API-token policy: format, scopes, forbidden families, scope registry.

Service-free: pure helpers and the committed registries only -- no Postgres,
no ClickHouse, no Docker.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from mcp_gateway.api.schemas.tokens import ApiTokenCreateIn, api_token_out
from mcp_gateway.auth.api_tokens import (
    DEFAULT_EXPIRY_DAYS,
    MAX_EXPIRY_DAYS,
    TOKEN_PREFIX,
    display_prefix,
    generate_api_token,
    hash_api_token,
    is_csrf_never_exempt_path,
    is_token_forbidden_path,
    is_user_forbidden_path,
    normalize_api_path,
    normalize_scopes,
    utcnow,
)
from mcp_gateway.auth.token_scopes import classify, registered_operations
from mcp_gateway.db.models import ApiToken


def test_token_format_is_distinct_from_agent_keys() -> None:
    token = generate_api_token()
    assert token.startswith(TOKEN_PREFIX)
    assert TOKEN_PREFIX == "mcpapi_"
    assert not token.startswith("mcpk_")
    # 32 random bytes -> 43 urlsafe characters after the prefix.
    assert len(token) > len(TOKEN_PREFIX) + 40
    assert generate_api_token() != token


def test_agent_key_authentication_registry_is_untouched() -> None:
    from mcp_gateway.auth.registry import AUTH_STRATEGIES
    from mcp_gateway.config import Settings

    assert "api_key" in AUTH_STRATEGIES
    agent_prefix = Settings.model_fields["agent_key_prefix"].default
    assert agent_prefix == "mcpk_"
    assert TOKEN_PREFIX != agent_prefix


def test_hash_is_sha256_hex_and_prefix_is_short() -> None:
    token = generate_api_token()
    digest = hash_api_token(token)
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)
    assert digest == hash_api_token(token)
    prefix = display_prefix(token)
    assert prefix.startswith(TOKEN_PREFIX)
    assert len(prefix) < len(token)
    assert token not in prefix


def test_normalize_scopes() -> None:
    assert normalize_scopes(None) == ["read"]
    assert normalize_scopes([]) == ["read"]
    assert normalize_scopes(["write"]) == ["write"]
    assert normalize_scopes(["write", "read", "write"]) == ["read", "write"]
    with pytest.raises(ValueError):
        normalize_scopes(["admin"])
    with pytest.raises(ValueError):
        normalize_scopes("read")  # type: ignore[arg-type]


def test_always_forbidden_families() -> None:
    forbidden = [
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/tokens",
        "/api/auth/tokens/3/rotate",
        "/api/auth/oidc/login",
        "/api/admin/bootstrap",
        "/api/admin/bootstrap-status",
        "/api/setup/complete",
        "/api/admin/config",
        "/api/admin/config/secrets/oidc_client_secret",
        "/api/admin/settings",
        "/api/admin/settings/trusted-cas",
        "/api/admin/users",
        "/api/admin/users/4",
        "/api/admin/audit/query",
        "/api/approvals/7/approve",
        "/api/admin/agents/4/rotate-key",
        "/api/user/agents/4/rotate-key",
        "/api/admin/skills/3/rotate-token",
        "/api/admin/skills/sources/2/rotate-credential",
        # The /api/v1 public prefix is checked as the same family.
        "/api/v1/auth/tokens",
        "/api/v1/admin/config",
    ]
    for path in forbidden:
        assert is_token_forbidden_path(path), path

    allowed = [
        "/api/health",
        "/api/me",
        "/api/admin/agents",
        "/api/admin/mcps/3/test",
        "/api/workspaces/2/mcps",
        "/api/admin/audit",
        "/api/admin/audit/columns",
        "/api/admin/cache",
    ]
    for path in allowed:
        assert not is_token_forbidden_path(path), path


def test_user_tokens_cannot_reach_admin_surface() -> None:
    assert is_user_forbidden_path("/api/admin/agents")
    assert is_user_forbidden_path("/api/v1/admin/workspaces/1")
    assert not is_user_forbidden_path("/api/workspaces/1")
    assert not is_user_forbidden_path("/api/me")


def test_csrf_never_exempt_families() -> None:
    for path in (
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/tokens",
        "/api/auth/oidc/callback",
        "/api/setup/complete",
        "/api/admin/bootstrap",
        "/api/v1/auth/tokens",
    ):
        assert is_csrf_never_exempt_path(path), path
    assert not is_csrf_never_exempt_path("/api/admin/agents")


def test_normalize_api_path() -> None:
    assert normalize_api_path("/api/v1") == "/api"
    assert normalize_api_path("/api/v1/admin/agents") == "/api/admin/agents"
    assert normalize_api_path("/api/admin/agents") == "/api/admin/agents"
    assert normalize_api_path("/mcp/guid") == "/mcp/guid"


def test_scope_classification_defaults_and_overrides() -> None:
    assert classify("GET", "/api/admin/agents") == "read"
    assert classify("POST", "/api/admin/agents") == "write"
    assert classify("POST", "/api/admin/audit/query") == "read"
    assert classify("POST", "/api/admin/mcps/{mcp_id}/test") == "read"
    assert classify("POST", "/api/admin/mcps/{mcp_id}/preflight") == "read"
    assert classify("POST", "/api/admin/mcps/{mcp_id}/pull-image") == "write"


def test_scope_registry_covers_the_committed_openapi_snapshot() -> None:
    import json
    from pathlib import Path

    snapshot = json.loads(
        (Path(__file__).resolve().parents[2] / "web/src/api/openapi.json").read_text(
            encoding="utf-8"
        )
    )
    expected = {
        f"{method.upper()} {path}": classify(method.upper(), path)
        for path, item in snapshot["paths"].items()
        for method in ("get", "post", "put", "patch", "delete", "head", "options")
        if method in item
    }
    assert registered_operations() == expected


def _row() -> ApiToken:
    now = utcnow()
    return ApiToken(
        id=7,
        admin_user_id=1,
        name="deploy",
        token_hash=hash_api_token("mcpapi_secret-value"),
        token_prefix="mcpapi_abcd1234",
        scopes=["read", "write"],
        expires_at=now + timedelta(days=90),
        created_at=now - timedelta(days=1),
        updated_at=now - timedelta(days=1),
    )


def test_read_projection_never_contains_plaintext_or_hash() -> None:
    out = api_token_out(_row())
    payload = out.model_dump_json()
    assert "mcpapi_secret-value" not in payload
    assert hash_api_token("mcpapi_secret-value") not in payload
    assert out.prefix == "mcpapi_abcd1234"
    assert out.owner_type == "admin"
    assert out.rotation_due is False


def test_expiry_validation_defaults_and_bounds() -> None:
    now = utcnow()
    with pytest.raises(ValidationError):
        ApiTokenCreateIn(name="x", expires_at=now - timedelta(minutes=1))
    with pytest.raises(ValidationError):
        ApiTokenCreateIn(name="x", expires_at=datetime(2030, 1, 1))  # naive
    with pytest.raises(ValidationError):
        ApiTokenCreateIn(name="x", expires_at=now + timedelta(days=MAX_EXPIRY_DAYS + 1))
    accepted = ApiTokenCreateIn(name="x", expires_at=now + timedelta(days=MAX_EXPIRY_DAYS))
    assert accepted.expires_at is not None
    assert ApiTokenCreateIn(name="x").expires_at is None  # handler applies the default
    assert DEFAULT_EXPIRY_DAYS == 90


def test_aware_datetime_roundtrip() -> None:
    assert ApiTokenCreateIn(name="x", expires_at=datetime.now(UTC) + timedelta(days=1)).name == "x"
