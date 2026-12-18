"""Single launch-spec and persistence resolver for downstream MCPs.

The catalog entry named by ``Mcp.catalog_key`` is authoritative: image,
command, env, and persistence (``data_path``) are re-resolved from it on every
launch, so catalog edits reach existing MCPs and stale DB snapshots self-heal.
The ``container_json`` / ``persistent`` / ``data_path`` snapshot on the row is
only a fallback for MCPs whose catalog entry no longer exists.

Both the admin API helpers (``api.services.mcp_cfg`` / ``_persistence``) and
the manager delegate here, so there is exactly one definition of the rule.
"""

from __future__ import annotations

from mcp_gateway.db.models import Mcp
from mcp_gateway.mcps.catalog import McpCatalogEntry, entry_config, get_catalog
from mcp_gateway.mcps.env_secrets import config_with_stored_env, decrypt_env_from_storage
from mcp_gateway.mcps.runtime import ContainerConfig


def catalog_entry(mcp: Mcp) -> McpCatalogEntry | None:
    """The catalog entry named by ``mcp.catalog_key``, if one is configured.

    The catalog is the authoritative launch source; ``None`` means there is no
    entry to resolve from (no key, or the entry was deleted/renamed) and the
    row snapshot is the fallback.
    """
    if not mcp.catalog_key:
        return None
    return get_catalog(mcp.catalog_key)


def snapshot_launch_config(mcp: Mcp) -> ContainerConfig:
    """Resolve the launch spec from the DB row snapshot (fallback path).

    Snapshot env values are masked, so the stored ``mcps.env`` column
    (decrypted) is authoritative and overlaid on ``container_json``.
    """
    return config_with_stored_env(ContainerConfig(**mcp.container_json), mcp.env)


def resolve_launch_config(mcp: Mcp) -> ContainerConfig:
    """Resolve the launch spec: catalog entry first, row snapshot otherwise.

    When ``mcp.catalog_key`` names a live entry, its image/command/env are
    authoritative and the row snapshot is ignored (the stored env is merged
    over the entry's defaults). Only a missing entry falls back to
    :func:`snapshot_launch_config`.
    """
    entry = catalog_entry(mcp)
    if entry is not None:
        return entry_config(entry, decrypt_env_from_storage(mcp.env))
    return snapshot_launch_config(mcp)


def resolve_persistence(mcp: Mcp) -> tuple[bool, str | None]:
    """Resolve ``(persistent, data_path)``: catalog entry first, snapshot otherwise.

    The catalog entry's persistence declaration is authoritative; the row's
    ``persistent`` / ``data_path`` columns are only read when the entry is gone.
    """
    entry = catalog_entry(mcp)
    if entry is not None:
        return entry.persistent, entry.data_path
    return mcp.persistent, mcp.data_path
