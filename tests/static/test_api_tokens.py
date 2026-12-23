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
    is_token_forbidden,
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


#: Operations that mint or reveal a credential (agent mcpk_ key, skill
#: catalog token, skill-source credential). Every one must be token-forbidden.
CREDENTIAL_MINTING_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("POST", "/api/admin/agents"),
    ("POST", "/api/admin/agents/{agent_id}/rotate-key"),
    ("POST", "/api/user/agents"),
    ("POST", "/api/user/agents/{agent_id}/rotate-key"),
    ("POST", "/api/admin/skills"),
    ("POST", "/api/admin/skills/{entry_id}/rotate-token"),
    ("POST", "/api/admin/skills/sources"),
    ("PUT", "/api/admin/skills/sources/{source_id}"),
    ("POST", "/api/admin/skills/sources/{source_id}/rotate-credential"),
)

#: Integration configuration and identity mutations whose writes carry secrets
#: or change who holds them; the catalog is refused for reads too because its
#: response models repeat header/default values that may be literal credentials.
SECRET_OR_CONFIGURATION_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("POST", "/api/admin/mcps"),
    ("PUT", "/api/admin/mcps/{mcp_id}"),
    ("DELETE", "/api/admin/mcps/{mcp_id}"),
    ("POST", "/api/admin/mcps/{mcp_id}/reconnect"),
    ("POST", "/api/admin/mcps/{mcp_id}/pull-image"),
    ("GET", "/api/admin/mcps/{mcp_id}/container-logs"),
    ("GET", "/api/admin/mcps/catalog"),
    ("GET", "/api/admin/mcps/catalog/{key}"),
    ("GET", "/api/admin/mcp-catalog"),
    ("GET", "/api/admin/mcp-catalog/revisions"),
    ("GET", "/api/admin/mcp-catalog/revisions/{revision_id}"),
    ("POST", "/api/admin/mcp-catalog"),
    ("PUT", "/api/admin/mcp-catalog/{key}"),
    ("DELETE", "/api/admin/mcp-catalog/{key}"),
    ("POST", "/api/admin/mcp-catalog/reload"),
    ("POST", "/api/admin/mcp-catalog/revisions/rollback"),
    ("POST", "/api/admin/mcp-catalog/revisions/{revision_id}/promote"),
    ("POST", "/api/admin/groups"),
    ("PUT", "/api/admin/groups/{group_id}"),
    ("DELETE", "/api/admin/groups/{group_id}"),
    ("POST", "/api/admin/groups/{group_id}/members"),
    ("PATCH", "/api/admin/groups/{group_id}/members/{user_id}"),
    ("DELETE", "/api/admin/groups/{group_id}/members/{user_id}"),
)

ALWAYS_FORBIDDEN_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("GET", "/api/auth/tokens"),
    ("POST", "/api/auth/tokens"),
    ("POST", "/api/auth/tokens/3/rotate"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/oidc/login"),
    ("POST", "/api/admin/bootstrap"),
    ("POST", "/api/setup/complete"),
    ("GET", "/api/admin/config"),
    ("PUT", "/api/admin/config/secrets/oidc_client_secret"),
    ("GET", "/api/admin/settings"),
    ("GET", "/api/admin/users"),
    ("POST", "/api/admin/audit/query"),
    ("POST", "/api/approvals/7/approve"),
)


def _path_variants(path: str) -> tuple[str, ...]:
    """The canonical path and its /api/v1 public alias."""
    if not path.startswith("/api/"):
        return (path,)
    return (path, "/api/v1" + path.removeprefix("/api"))


def test_forbidden_matrix_is_method_aware() -> None:
    for method, template in (
        ALWAYS_FORBIDDEN_OPERATIONS
        + CREDENTIAL_MINTING_OPERATIONS
        + SECRET_OR_CONFIGURATION_OPERATIONS
    ):
        for path in _path_variants(template):
            assert is_token_forbidden(method, path), (method, path)


def test_credential_minting_routes_are_forbidden_for_every_owner() -> None:
    for method, template in CREDENTIAL_MINTING_OPERATIONS:
        for path in _path_variants(template):
            assert is_token_forbidden(method, path), (method, path)
            if path.startswith(("/api/admin", "/api/v1/admin")):
                # Admin-family writes are also outside a user-owned token.
                assert is_user_forbidden_path(path), (method, path)


def test_safe_reads_stay_available() -> None:
    allowed = [
        ("GET", "/api/health"),
        ("GET", "/api/me"),
        ("GET", "/api/admin/agents"),
        ("GET", "/api/admin/agents/1"),
        ("GET", "/api/user/agents"),
        ("GET", "/api/admin/mcps"),
        ("GET", "/api/admin/mcps/3"),
        ("GET", "/api/admin/mcps/3/events"),
        ("POST", "/api/admin/mcps/3/preflight"),
        ("POST", "/api/admin/mcps/3/test"),
        ("GET", "/api/admin/skills"),
        ("GET", "/api/admin/skills/sources"),
        ("GET", "/api/admin/groups"),
        ("GET", "/api/admin/policies"),
        ("POST", "/api/admin/policies"),
        ("GET", "/api/admin/audit"),
        ("GET", "/api/admin/audit/columns"),
        ("GET", "/api/admin/cache"),
        ("DELETE", "/api/admin/cache"),
        ("GET", "/api/workspaces/2/mcp-catalog"),
    ]
    for method, template in allowed:
        for path in _path_variants(template):
            assert not is_token_forbidden(method, path), (method, path)


def test_unsafe_write_family_is_not_a_safe_read_exception() -> None:
    # Only the pinned read-only diagnostics escape the write family.
    assert is_token_forbidden("POST", "/api/admin/mcps/3/reconnect")
    assert is_token_forbidden("POST", "/api/admin/mcps/3/pull-image")
    assert is_token_forbidden("PUT", "/api/admin/skills/3")
    assert is_token_forbidden("POST", "/api/admin/skills/sources/2/sync")
    assert is_token_forbidden("POST", "/api/admin/mcps/3/test/")  # trailing slash fails closed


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
    # Always token-forbidden, so the method default (write) is the honest
    # fail-closed classification; no read-only override exists for it.
    assert classify("POST", "/api/admin/audit/query") == "write"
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


#: Field names whose presence in an operation schema means a credential can
#: cross the wire (agent key, skill catalog token, source credential, session
#: token, password). ``secret`` is excluded: it is a boolean flag, not a value.
CREDENTIAL_FIELD_NAMES = frozenset({"api_key", "catalog_token", "credential", "token", "password"})

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


def _credential_fields(node: object, schemas: dict, seen: set[str]) -> set[str]:
    """Credential-valued property names reachable from one schema node."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[-1]
            if name in seen:
                return set()
            seen.add(name)
            return _credential_fields(schemas[name], schemas, seen)
        found: set[str] = set()
        properties = node.get("properties")
        if isinstance(properties, dict):
            found |= set(properties) & CREDENTIAL_FIELD_NAMES
        for value in node.values():
            found |= _credential_fields(value, schemas, seen)
        return found
    if isinstance(node, list):
        found = set()
        for value in node:
            found |= _credential_fields(value, schemas, seen)
        return found
    return set()


def test_operations_returning_credentials_are_token_forbidden() -> None:
    """Any operation whose schemas expose a credential must refuse tokens.

    Table-driven from the committed OpenAPI snapshot rather than a second
    hand list: a new handler that returns ``api_key``/``catalog_token``/
    ``credential`` fails this test until its operation is forbidden too.
    """
    import json
    from pathlib import Path

    snapshot = json.loads(
        (Path(__file__).resolve().parents[2] / "web/src/api/openapi.json").read_text(
            encoding="utf-8"
        )
    )
    schemas = snapshot["components"]["schemas"]
    offenders: list[tuple[str, str, list[str]]] = []
    for path, item in snapshot["paths"].items():
        if not isinstance(item, dict):
            continue
        for method in _HTTP_METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            fields = _credential_fields(operation, schemas, set())
            if fields and not is_token_forbidden(method.upper(), path):
                offenders.append((method.upper(), path, sorted(fields)))
    assert offenders == []


async def test_agent_mcp_accepts_agent_keys_and_rejects_rest_tokens() -> None:
    """L6: /mcp/{guid} stays an mcpk_ data plane; mcpapi_ tokens do not enter."""
    from mcp_gateway.auth.keys import generate_agent_api_key, hash_token
    from mcp_gateway.db.models import Agent
    from mcp_gateway.proxy.auth_strategies import ApiKeyStrategy
    from mcp_gateway.proxy.http_transport import _bearer_token

    agent_key = generate_agent_api_key("mcpk_")
    agent = Agent(
        id=1,
        name="agent",
        workspace_id=1,
        api_key_hash=hash_token(agent_key),
        key_prefix="mcpk_abcd1234",
    )
    strategy = ApiKeyStrategy()
    assert (await strategy.authenticate(agent, agent_key)).ok is True

    rest_token = generate_api_token()
    assert rest_token.startswith(TOKEN_PREFIX)
    assert (await strategy.authenticate(agent, rest_token)).ok is False

    scope = {"headers": [(b"authorization", f"Bearer {agent_key}".encode())]}
    assert _bearer_token(scope) == agent_key
    scope = {"headers": [(b"authorization", f"Bearer {rest_token}".encode())]}
    assert _bearer_token(scope) == rest_token
