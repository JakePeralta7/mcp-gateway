"""Service-free tests for the first-admin password policy.

The policy (length floor + blocklist) applies at first-admin creation only;
``verify_password``/login are untouched, proven here by round-tripping a
blocklisted password through hash/verify.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mcp_gateway.api.schemas.auth import BootstrapIn
from mcp_gateway.auth.passwords import hash_password, validate_new_admin_password, verify_password

STRONG = "correct-horse-battery-staple-42"


def test_strong_password_accepted() -> None:
    validate_new_admin_password(STRONG)
    validate_new_admin_password("correct-horse-1")  # exactly 15 chars


def test_short_password_rejected() -> None:
    with pytest.raises(ValueError, match="at least 15"):
        validate_new_admin_password("correct-horse1")  # 14 chars


@pytest.mark.parametrize(
    "password",
    [
        "password123456789",
        "MyPasswordIsLong42",
        "mcp-gateway-please-42",
        "MCPGatewayPlease42",
        "admin-admin-admin-1",
        "letmein-letmein-123",
        "qwerty-qwerty-qwerty",
    ],
)
def test_blocklisted_passwords_rejected_case_insensitive(password: str) -> None:
    assert len(password) >= 15
    with pytest.raises(ValueError, match="too predictable"):
        validate_new_admin_password(password)


def test_login_primitives_unaffected_by_policy() -> None:
    # A pre-policy credential still verifies: login never applies the policy.
    blocked = "password123456789"
    with pytest.raises(ValueError, match="too predictable"):
        validate_new_admin_password(blocked)
    assert verify_password(hash_password(blocked), blocked)
    assert not verify_password(hash_password(blocked), "wrong-password")


def test_bootstrap_schema_enforces_policy() -> None:
    ok = BootstrapIn(username="root-admin", password=STRONG, setup_token="tok")
    assert ok.setup_token == "tok"

    with pytest.raises(ValidationError):
        BootstrapIn(username="root-admin", password="correct-horse1", setup_token="tok")
    with pytest.raises(ValidationError):
        BootstrapIn(username="root-admin", password="password123456789", setup_token="tok")


def test_bootstrap_schema_allows_missing_token() -> None:
    # Missing token is a 403 from the handler (counted against the budget),
    # not a schema 422.
    body = BootstrapIn(username="root-admin", password=STRONG)
    assert body.setup_token is None
