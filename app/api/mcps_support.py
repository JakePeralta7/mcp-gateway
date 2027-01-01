"""Shared helpers for the admin MCP API modules.

Keeps launch/catalog/env/lookup logic in one place so the route modules
stay focused on HTTP concerns without duplicating behavior.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.schemas.mcps import McpCatalogEntryOut, McpIn
from app.api.services import catalog_entry_out
from app.config_store import ConfigStore
from app.db.models import Mcp
from app.mcps.catalog import (
    McpCatalogEntry,
    effective_high_privilege,
    entry_config,
    get_catalog,
)
from app.mcps.env_secrets import encrypt_env_for_storage
from app.mcps.handle import mcp_slug

logger = logging.getLogger(__name__)


async def _load_mcp(db: AsyncSession, mcp_id: int) -> Mcp | None:
    stmt = select(Mcp).where(Mcp.id == mcp_id).options(selectinload(Mcp.workspace))
    return (await db.execute(stmt)).scalar_one_or_none()


async def _ensure_slug_available(
    db: AsyncSession, workspace_id: int, name: str, *, exclude_id: int | None = None
) -> None:
    """Reject names that would share a container/data-volume name."""
    slug = mcp_slug(name)
    stmt = select(Mcp.id, Mcp.name).where(Mcp.workspace_id == workspace_id)
    if exclude_id is not None:
        stmt = stmt.where(Mcp.id != exclude_id)
    for _, other_name in (await db.execute(stmt)).all():
        if mcp_slug(other_name) == slug:
            raise HTTPException(
                status_code=409,
                detail="mcp name collides with another MCP's container name in this workspace",
            )


def _merge_env(
    entry,
    body: McpIn,
    mcp: Mcp,
    *,
    key_provider: ConfigStore | None = None,
) -> dict[str, Any] | None:
    """Fold a request payload into the stored env, protecting secrets.

    The response path never returns secret values, so a round-trip edit is
    always missing them. Without this merge, saving a form would silently wipe
    every credential the admin never saw. Therefore:

    * a key present in ``env`` is set, including ``""`` (an explicit clear);
    * a key absent from ``env`` keeps its stored value;
    * ``clear_secrets`` drops those stored secrets unconditionally.

    ``clear_secrets`` is restricted to secrets so a client cannot clear a
    plain-text value it can already see by naming it there.
    """
    secret_names = entry.secret_env
    invalid = [name for name in body.clear_secrets if name not in secret_names]
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=(
                "clear_secrets may only name secret env vars of the catalog entry: "
                + ", ".join(sorted(invalid))
            ),
        )
    merged = dict(mcp.env or {})
    merged.update(body.env or {})
    for name in body.clear_secrets:
        merged.pop(name, None)
    # Seal catalog-secret values at rest (preserved wrappers pass through);
    # non-secret values stay plaintext JSON by design.
    return encrypt_env_for_storage(merged, secret_names, key_provider=key_provider) or None


def _resolve_cfg(body: McpIn):
    """Resolve the launch spec from a catalog entry."""
    entry = get_catalog(body.catalog_key)
    if entry is None:
        raise HTTPException(status_code=400, detail="unknown catalog entry")
    return entry, entry_config(entry, body.env)


def _snapshot(cfg) -> dict:
    """Snapshot launch config with *no* env or header values copied into the row.

    The snapshot is only a fallback/display copy: it used to strip just the
    catalog-declared secrets, so a mislabeled or arbitrary user key still
    persisted its plaintext value here. Now every env value is masked (keys
    kept, values ``""``) regardless of declaration, and every
    ``http.headers`` value is masked the same way — a header may carry a
    literal credential rather than an ``${ENV}`` template, and that literal
    must not persist plaintext in the row either. Launch paths take env
    from the ``mcps.env`` column (decrypted, see ``mcps/env_secrets.py``),
    overlaying it on this snapshot when the catalog entry is gone.
    """
    update: dict[str, object] = {"env": {k: "" for k in cfg.env}}
    if cfg.http is not None:
        update["http"] = cfg.http.model_copy(update={"headers": {k: "" for k in cfg.http.headers}})
    safe = cfg.model_copy(update=update)
    return safe.model_dump()


def _catalog_entry_out(entry: McpCatalogEntry) -> McpCatalogEntryOut:
    """Serialize a catalog row with the server-authoritative privilege flag.

    high_privilege is a floor, not just the stored column: rows seeded before
    migration 0004 carry the default (false), and the policy write-time guard
    enforces DB OR shipped (see mcps.catalog.effective_high_privilege). The UI
    derives its pre-save wildcard warning from this read, so it must report the
    same value the server will enforce.
    """
    return catalog_entry_out(
        replace(
            entry,
            high_privilege=effective_high_privilege(entry.key, entry.high_privilege),
        )
    )
