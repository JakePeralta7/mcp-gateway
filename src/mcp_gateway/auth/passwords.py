"""Admin password hashing (argon2id) and first-admin password policy."""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()

# First-admin creation only (login is unchanged): a minimum length plus a
# case-insensitive substring blocklist of context and common-password words,
# so derivatives such as "mcp-gateway..." or "...password..." are rejected too.
MIN_ADMIN_PASSWORD_LENGTH = 15
_BLOCKED_PASSWORD_TERMS = (
    "mcp-gateway",
    "mcp_gateway",
    "mcpgateway",
    "admin",
    "password",
    "passw0rd",
    "p@ssw0rd",
    "letmein",
    "changeme",
    "qwerty",
    "welcome",
    "iloveyou",
    "monkey",
    "dragon",
    "football",
    "baseball",
    "sunshine",
    "master",
    "shadow",
    "superman",
    "trustno1",
    "secret",
    "default",
    "123456",
    "123123",
    "111111",
)


def validate_new_admin_password(password: str) -> None:
    """Raise ``ValueError`` when a *new* first-admin password is too weak.

    Applied at first-admin creation only (API bootstrap and the operator
    CLI); the login path never calls this, so existing credentials keep
    working regardless of this policy.
    """
    if len(password) < MIN_ADMIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_ADMIN_PASSWORD_LENGTH} characters")
    lowered = password.lower()
    if any(term in lowered for term in _BLOCKED_PASSWORD_TERMS):
        raise ValueError(
            "password is too predictable; avoid common words and "
            "mcp-gateway-related terms"
        )


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
