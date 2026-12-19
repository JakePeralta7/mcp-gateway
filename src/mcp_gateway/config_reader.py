"""Narrow read-only contract for runtime configuration consumers.

Deep modules (the database retry policy, the RBAC grant cache) need a few
runtime values but must stay unit-testable without configuring the
process-wide :class:`~mcp_gateway.config_store.ConfigStore` singleton. They
accept any object implementing :class:`ConfigReader`; ``ConfigStore``
satisfies it structurally and stays the composition default at the edge.

:class:`RuntimeSnapshot` is the immutable, versioned implementation of that
contract: one instance per request, so every read in a request sees one
revision even when a reload lands mid-flight.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ConfigReader(Protocol):
    """Read-only subset of ``ConfigStore`` used by deep modules."""

    def get(self, key: str, default: Any = None) -> Any: ...


@dataclass(frozen=True)
class RuntimeSnapshot:
    """Immutable, versioned view of the database-backed runtime configuration.

    A reload publishes a new snapshot instead of mutating the current one, so a
    request that captures it once keeps one revision even when a Postgres
    NOTIFY reload lands mid-request. Bootstrap inputs (the DSN and master key)
    are deliberately absent: they are fixed for the process in
    :mod:`mcp_gateway.bootstrap` and never change with the runtime revision.

    The mappings are copied and read-only. Secret values are available through
    :meth:`get_secret` for internal consumers but are excluded from repr().
    """

    revision: int
    loaded: bool
    values: Mapping[str, Any] = field(default_factory=dict)
    secrets: Mapping[str, str] = field(default_factory=dict, repr=False)
    applied_values: Mapping[str, Any] = field(default_factory=dict)
    applied_secrets: Mapping[str, str] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))
        object.__setattr__(self, "secrets", MappingProxyType(dict(self.secrets)))
        object.__setattr__(self, "applied_values", MappingProxyType(dict(self.applied_values)))
        object.__setattr__(self, "applied_secrets", MappingProxyType(dict(self.applied_secrets)))

    def get(self, key: str, default: Any = None) -> Any:
        """Read a non-secret value; callers pass the registry default."""
        return self.values.get(key, default)

    def get_secret(self, key: str) -> str | None:
        """Read a decrypted secret (never log or return this)."""
        return self.secrets.get(key)

    def get_effective(self, key: str, default: Any = None) -> Any:
        """Read the value currently applied to this process."""
        if key in self.applied_values:
            return self.applied_values[key]
        return self.get(key, default)

    def get_effective_secret(self, key: str) -> str | None:
        if key in self.applied_secrets:
            return self.applied_secrets[key]
        return self.get_secret(key)


@runtime_checkable
class MasterKeyProvider(Protocol):
    """Minimal secret-key source for the env-at-rest helpers.

    ``ConfigStore`` satisfies it structurally; helpers accept any provider so
    encryption tests never configure the process-wide singleton.
    """

    @property
    def master_key(self) -> bytes: ...
