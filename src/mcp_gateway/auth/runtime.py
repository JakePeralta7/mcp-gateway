"""Explicit auth/security runtime configuration (OBS-01/EAB-43).

The auth and security helpers used to read the process-wide ``settings``
singleton at call time. That made every cookie/session/OIDC policy decision
depend on mutable global state and forced tests to monkeypatch module globals.
This module is the one typed value object those helpers consume instead:

- request paths build it from the per-request ``RuntimeSnapshot``
  (``AuthRuntime.from_reader``) through the ``get_auth_runtime`` dependency;
- composition/bootstrap builds it from the loaded ``Settings`` object
  (``AuthRuntime.from_settings``) for middlewares and startup-bound clients;
- tests construct it directly with only the fields they exercise.

Reading ``get_effective`` values keeps the pre-existing behaviour: every key
here is restart-required, so a desired-but-not-yet-applied reload must not
change a live process's auth policy.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from mcp_gateway.config_registry import CONFIG_SPECS

logger = logging.getLogger(__name__)


class AuthConfigReader(Protocol):
    """Read-only config source accepted by :meth:`AuthRuntime.from_reader`.

    ``RuntimeSnapshot`` and ``ConfigStore`` both satisfy it structurally.
    """

    def get(self, key: str, default: Any = None) -> Any: ...

    def get_secret(self, key: str) -> str | None: ...

    def get_effective(self, key: str, default: Any = None) -> Any: ...

    def get_effective_secret(self, key: str) -> str | None: ...


def _effective(reader: AuthConfigReader, key: str) -> Any:
    spec = CONFIG_SPECS[key]
    return spec.validate(reader.get_effective(key, spec.default))


def _effective_secret(reader: AuthConfigReader, key: str) -> str:
    return reader.get_effective_secret(key) or ""


def _default(key: str) -> Any:
    return CONFIG_SPECS[key].default


def _tuple_default(key: str) -> tuple[str, ...]:
    return tuple(_default(key) or ())


@dataclass(frozen=True)
class AuthRuntime:
    """One revision of the auth/security policy values.

    Defaults mirror the registry defaults so tests can name only the field
    under test; production paths always fill every field from a reader.
    Secrets are excluded from ``repr``.
    """

    session_cookie_name: str = _default("session_cookie_name")
    session_cookie_secure: bool = _default("session_cookie_secure")
    public_base_url: str = _default("public_base_url")
    session_ttl_hours: int = _default("session_ttl_hours")
    csrf_secret: str = field(default="", repr=False)
    approval_secret: str = field(default="", repr=False)
    agent_key_prefix: str = _default("agent_key_prefix")
    trusted_proxies: str = _default("trusted_proxies")
    oidc_issuer_url: str = _default("oidc_issuer_url")
    oidc_client_id: str = _default("oidc_client_id")
    oidc_client_secret: str = field(default="", repr=False)
    oidc_redirect_uri: str = _default("oidc_redirect_uri")
    oidc_allowed_groups: tuple[str, ...] = _tuple_default("oidc_allowed_groups")
    oidc_role_claim: str = _default("oidc_role_claim")
    oidc_jwks_cache_ttl: int = _default("oidc_jwks_cache_ttl")
    oidc_ssl_verify: bool = _default("oidc_ssl_verify")
    allowed_origins: tuple[str, ...] = _tuple_default("allowed_origins")
    allowed_hosts: tuple[str, ...] = _tuple_default("allowed_hosts")

    @classmethod
    def from_reader(cls, reader: AuthConfigReader) -> AuthRuntime:
        """Build from a runtime config reader (the request ``RuntimeSnapshot``)."""
        return cls(
            session_cookie_name=_effective(reader, "session_cookie_name"),
            session_cookie_secure=_effective(reader, "session_cookie_secure"),
            public_base_url=_effective(reader, "public_base_url"),
            session_ttl_hours=_effective(reader, "session_ttl_hours"),
            csrf_secret=_effective_secret(reader, "csrf_secret"),
            approval_secret=_effective_secret(reader, "approval_secret"),
            agent_key_prefix=_effective(reader, "agent_key_prefix"),
            trusted_proxies=_effective(reader, "trusted_proxies"),
            oidc_issuer_url=_effective(reader, "oidc_issuer_url"),
            oidc_client_id=_effective(reader, "oidc_client_id"),
            oidc_client_secret=_effective_secret(reader, "oidc_client_secret"),
            oidc_redirect_uri=_effective(reader, "oidc_redirect_uri"),
            oidc_allowed_groups=tuple(_effective(reader, "oidc_allowed_groups") or ()),
            oidc_role_claim=_effective(reader, "oidc_role_claim"),
            oidc_jwks_cache_ttl=_effective(reader, "oidc_jwks_cache_ttl"),
            oidc_ssl_verify=_effective(reader, "oidc_ssl_verify"),
            allowed_origins=tuple(_effective(reader, "allowed_origins") or ()),
            allowed_hosts=tuple(_effective(reader, "allowed_hosts") or ()),
        )

    @classmethod
    def from_settings(cls, source: Any) -> AuthRuntime:
        """Build from a ``Settings``-shaped object (composition/bootstrap only).

        Duck-typed on attribute names so this module never imports the
        settings module itself.
        """
        return cls(
            session_cookie_name=source.session_cookie_name,
            session_cookie_secure=source.session_cookie_secure,
            public_base_url=source.public_base_url,
            session_ttl_hours=source.session_ttl_hours,
            csrf_secret=source.csrf_secret or "",
            approval_secret=source.approval_secret or "",
            agent_key_prefix=source.agent_key_prefix,
            trusted_proxies=source.trusted_proxies,
            oidc_issuer_url=source.oidc_issuer_url,
            oidc_client_id=source.oidc_client_id,
            oidc_client_secret=source.oidc_client_secret or "",
            oidc_redirect_uri=source.oidc_redirect_uri,
            oidc_allowed_groups=tuple(source.oidc_allowed_groups or ()),
            oidc_role_claim=source.oidc_role_claim,
            oidc_jwks_cache_ttl=source.oidc_jwks_cache_ttl,
            oidc_ssl_verify=source.oidc_ssl_verify,
            allowed_origins=tuple(source.allowed_origins or ()),
            allowed_hosts=tuple(source.allowed_hosts or ()),
        )

    @property
    def session_cookie_secure_effective(self) -> bool:
        """Effective Secure flag, warning when HTTPS is served without it."""
        if not self.session_cookie_secure and self.public_base_url.startswith("https://"):
            logger.warning(
                "session_cookie_secure=false but public_base_url uses HTTPS. "
                "Enable session_cookie_secure in the Settings UI."
            )
        return self.session_cookie_secure

    @property
    def oidc_enabled(self) -> bool:
        """Whether the human OIDC login flow has an issuer and a client."""
        return bool(self.oidc_issuer_url and self.oidc_client_id)

    def allowed_group_values(self) -> frozenset[str]:
        """Operator-configured OIDC login gate groups (empty = fail closed)."""
        raw: object = self.oidc_allowed_groups
        values: set[str] = set()
        if isinstance(raw, str):
            values.update(part.strip() for part in raw.split(","))
        elif isinstance(raw, (list, tuple, set, frozenset)):
            for item in raw:
                if isinstance(item, str):
                    values.add(item.strip())
        values.discard("")
        return frozenset(values)
