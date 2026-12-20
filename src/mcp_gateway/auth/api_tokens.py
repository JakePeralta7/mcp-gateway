"""API-token bearer authentication: generation, lookup, scope and path policy.

Plaintext tokens are ``mcpapi_`` + 32 random bytes (256 bits), shown once at
creation; only the SHA-256 hex digest is stored (``db.models.ApiToken``, hub
ADR 0022). Validation lives here so the CSRF middleware (which waives CSRF
only for a bearer token that actually validates in the database) and the auth
dependencies share one implementation.

Two principals can own a token: an ``AdminUser`` (instance administrator) or
an OIDC ``User``. The principal split is enforced next to the auth boundary:
user-owned tokens may never call ``/api/admin/*``, while admin-owned tokens
may use the admin API except the always-forbidden families below.

The agent data-plane credential (``mcpk_`` keys on ``/mcp/{agent_guid}``) is a
different credential with a different prefix, storage and validation path and
is deliberately untouched by this module.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.db.models import AdminUser, ApiToken, User

logger = logging.getLogger(__name__)

#: Distinct from the agent key prefix (``mcpk_``); never reuse that space.
TOKEN_PREFIX = "mcpapi_"
TOKEN_RANDOM_BYTES = 32  # 256 bits
TOKEN_PREFIX_LENGTH = 15  # "mcpapi_" + 8 display characters

DEFAULT_EXPIRY_DAYS = 90
MAX_EXPIRY_DAYS = 365
LAST_USED_THROTTLE = timedelta(minutes=1)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SCOPE_READ = "read"
SCOPE_WRITE = "write"
ALLOWED_SCOPES: tuple[str, ...] = (SCOPE_READ, SCOPE_WRITE)

#: Families API tokens may never call, whatever the method or owner:
#: token management, login/logout/OIDC/bootstrap/setup, config/settings and
#: secrets, user/account administration, HITL approval decisions (HMAC-only),
#: ad-hoc audit SQL, and the MCP catalog administration surface. The catalog is
#: always refused -- not only for writes -- because its read models carry
#: header/default values that may be literal credentials, and its revision
#: snapshots repeat them. Credential suffixes (agent/skill rotation) are
#: refused anywhere they appear.
FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "/api/auth",
    "/api/setup",
    "/api/admin/bootstrap",
    "/api/admin/config",
    "/api/admin/settings",
    "/api/admin/users",
    "/api/approvals",
    "/api/admin/mcp-catalog",
    "/api/admin/mcps/catalog",
)
FORBIDDEN_EXACT_PATHS: frozenset[str] = frozenset({"/api/admin/audit/query"})
#: Credential rotation and the unredacted container log tail: a token must not
#: be able to read whatever a downstream process printed (including env values).
FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    "/rotate-key",
    "/rotate-token",
    "/rotate-credential",
    "/container-logs",
)

#: Families whose *unsafe* methods are forbidden: credential minting (agent
#: and skill creation returns a fresh key/token, skill sources accept a
#: credential), secret-bearing MCP configuration (env values, reconnect/pull),
#: and group identity mutations. Safe reads stay available; the catalog is
#: refused entirely above.
FORBIDDEN_WRITE_PREFIXES: tuple[str, ...] = (
    "/api/admin/agents",
    "/api/user/agents",
    "/api/admin/skills",
    "/api/admin/mcps",
    "/api/admin/groups",
)

#: Admin paths a user-owned token may never reach (the principal split).
USER_FORBIDDEN_PREFIXES: tuple[str, ...] = ("/api/admin",)

#: Paths that stay CSRF-bound even when a bearer token validates.
_CSRF_NEVER_EXEMPT_EXACT: frozenset[str] = frozenset({"/api/auth/login", "/api/auth/logout"})
_CSRF_NEVER_EXEMPT_PREFIXES: tuple[str, ...] = (
    "/api/auth/",
    "/api/setup",
    "/api/admin/bootstrap",
)


def utcnow() -> datetime:
    """Timezone-aware current time (the token tables store timestamptz)."""
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    """Read naive datetimes (driver/test doubles) as UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def generate_api_token() -> str:
    """A fresh plaintext token; callers show it once and store only its hash."""
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_RANDOM_BYTES)


def hash_api_token(plaintext: str) -> str:
    """The SHA-256 hex digest stored in place of the plaintext token."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def display_prefix(plaintext: str) -> str:
    """Short non-sensitive label for lists and audit details."""
    return plaintext[:TOKEN_PREFIX_LENGTH]


def bearer_plaintext(headers: Mapping[str, str]) -> str | None:
    """The Bearer credential when the Authorization header carries one.

    Header names are matched case-insensitively. An ``Authorization`` header
    with a non-bearer scheme (or an empty credential) returns ``None``: the
    request then has no bearer credential, but it also never falls back to
    the session cookie once a *bearer* value is present -- that decision is
    the dependency's, based on this same helper.
    """
    header = ""
    for key, value in headers.items():
        if key.lower() == "authorization":
            header = value
            break
    scheme, _, credential = header.partition(" ")
    if scheme.lower() != "bearer" or not credential.strip():
        return None
    return credential.strip()


def normalize_scopes(raw: object) -> list[str]:
    """Validate and normalise requested scopes; raises ``ValueError``.

    ``None``/empty defaults to ``read``; duplicates collapse and the order is
    always read-then-write (write implies read at enforcement time).
    """
    if raw is None:
        return [SCOPE_READ]
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ValueError("scopes must be a list of strings")
    unknown = sorted({item for item in raw if item not in ALLOWED_SCOPES})
    if unknown:
        raise ValueError(f"unknown scope(s): {', '.join(unknown)}")
    if not raw:
        return [SCOPE_READ]
    return [scope for scope in ALLOWED_SCOPES if scope in raw]


def normalize_api_path(path: str) -> str:
    """Map the additive ``/api/v1`` public prefix onto the canonical router path."""
    if path == "/api/v1":
        return "/api"
    if path.startswith("/api/v1/"):
        return "/api" + path[len("/api/v1") :]
    return path


def _is_read_only_unsafe(method: str, normalized: str) -> bool:
    """Pinned read-only POSTs stay usable inside a write-forbidden family.

    Matches exactly ``/api/admin/mcps/{mcp_id}/(preflight|test)`` so a future
    deeper route ending in the same word cannot inherit the exception.
    """
    parts = normalized.split("/")
    return (
        method.upper() == "POST"
        and len(parts) == 6
        and parts[:4] == ["", "api", "admin", "mcps"]
        and parts[5] in {"preflight", "test"}
    )


def is_token_forbidden(method: str, path: str) -> bool:
    """Whether token auth may never call *method* *path* (owner-independent).

    Two layers: families that are refused for every method (auth lifecycle,
    token management, settings/config/secrets, user administration, approvals,
    ad-hoc audit SQL, the MCP catalog) and families whose unsafe methods are
    refused (credential minting, secret-bearing MCP configuration, group
    identity mutations). The versioned ``/api/v1`` prefix is the same path.
    """
    normalized = normalize_api_path(path)
    if normalized in FORBIDDEN_EXACT_PATHS:
        return True
    if normalized.startswith(FORBIDDEN_PREFIXES):
        return True
    if normalized.endswith(FORBIDDEN_SUFFIXES):
        return True
    if method.upper() not in SAFE_METHODS and normalized.startswith(FORBIDDEN_WRITE_PREFIXES):
        return not _is_read_only_unsafe(method, normalized)
    return False


def is_user_forbidden_path(path: str) -> bool:
    """Whether a user-owned token may never call *path* (admin surface)."""
    return normalize_api_path(path).startswith(USER_FORBIDDEN_PREFIXES)


def is_csrf_never_exempt_path(path: str) -> bool:
    """Login/logout/OIDC/token management, setup and bootstrap stay CSRF-bound."""
    normalized = normalize_api_path(path)
    if normalized in _CSRF_NEVER_EXEMPT_EXACT:
        return True
    return normalized.startswith(_CSRF_NEVER_EXEMPT_PREFIXES)


@dataclass(frozen=True)
class TokenPrincipal:
    """A validated API token plus the principal that owns it."""

    token_id: int
    name: str
    prefix: str
    scopes: tuple[str, ...]
    admin: AdminUser | None = None
    user: User | None = None

    @property
    def principal_type(self) -> str:
        return "admin" if self.admin is not None else "user"

    @property
    def principal_id(self) -> int:
        return self.admin.id if self.admin is not None else (self.user.id if self.user else 0)

    @property
    def is_admin(self) -> bool:
        return self.admin is not None

    @property
    def username(self) -> str:
        if self.admin is not None:
            return self.admin.username
        return self.user.username if self.user is not None else ""

    def allows(self, required_scope: str) -> bool:
        """Whether the token's scopes satisfy one required scope.

        ``write`` implies ``read`` (hub ADR 0022 scope model).
        """
        if required_scope == SCOPE_READ:
            return SCOPE_READ in self.scopes or SCOPE_WRITE in self.scopes
        return SCOPE_WRITE in self.scopes


def _is_live(row: ApiToken, now: datetime) -> bool:
    if row.revoked_at is not None:
        return False
    return _aware(row.expires_at) > now


async def validate_api_token(db: AsyncSession, plaintext: str) -> ApiToken | None:
    """The live token row for *plaintext*, else ``None`` (read-only).

    Unknown, expired and revoked tokens share one answer so callers cannot
    distinguish them; owner checks are the caller's (``authenticate_api_token``).
    """
    if not plaintext:
        return None
    stmt = select(ApiToken).where(ApiToken.token_hash == hash_api_token(plaintext))
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None or not _is_live(row, utcnow()):
        return None
    return row


async def authenticate_api_token(db: AsyncSession, plaintext: str) -> TokenPrincipal | None:
    """Resolve a live token to its owner, throttling ``last_used_at`` writes.

    Returns ``None`` for unknown, expired or revoked tokens, for tokens whose
    owner row is gone, and for disabled users -- one uniform answer. The
    last-used write is best effort: a failure is logged and never fails the
    request (the throttle keeps a busy token to at most one write per minute).
    """
    row = await validate_api_token(db, plaintext)
    if row is None:
        return None
    admin: AdminUser | None = None
    user: User | None = None
    if row.admin_user_id is not None:
        admin = await db.get(AdminUser, row.admin_user_id)
    elif row.user_id is not None:
        user = await db.get(User, row.user_id)
    if admin is None and user is None:
        return None
    if user is not None and not user.enabled:
        return None

    now = utcnow()
    if row.last_used_at is None or now - _aware(row.last_used_at) >= LAST_USED_THROTTLE:
        row.last_used_at = now
        try:
            await db.commit()
        except Exception:  # noqa: BLE001 - last-used tracking never fails the request
            logger.exception("api_token_last_used_update_failed", extra={"token_id": row.id})
            await db.rollback()

    return TokenPrincipal(
        token_id=row.id,
        name=row.name,
        prefix=row.token_prefix,
        scopes=tuple(row.scopes or (SCOPE_READ,)),
        admin=admin,
        user=user,
    )
