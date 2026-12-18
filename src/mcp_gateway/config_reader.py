"""Narrow read-only contract for runtime configuration consumers.

Deep modules (the database retry policy, the RBAC grant cache) need a few
runtime values but must stay unit-testable without configuring the
process-wide :class:`~mcp_gateway.config_store.ConfigStore` singleton. They
accept any object implementing :class:`ConfigReader`; ``ConfigStore``
satisfies it structurally and stays the composition default at the edge.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ConfigReader(Protocol):
    """Read-only subset of ``ConfigStore`` used by deep modules."""

    def get(self, key: str, default: Any = None) -> Any: ...


@runtime_checkable
class MasterKeyProvider(Protocol):
    """Minimal secret-key source for the env-at-rest helpers.

    ``ConfigStore`` satisfies it structurally; helpers accept any provider so
    encryption tests never configure the process-wide singleton.
    """

    @property
    def master_key(self) -> bytes: ...
