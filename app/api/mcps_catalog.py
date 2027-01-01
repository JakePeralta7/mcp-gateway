"""Admin API: builtin MCP catalog read endpoints."""

from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.mcps_support import _catalog_entry_out
from app.api.schemas.mcps import McpCatalogEntryOut
from app.db.models import McpCatalogEntry as CatalogEntryRow
from app.db.session import get_session
from app.mcps.catalog_store import entry_from_row


async def list_catalog_entries(
    db: AsyncSession = Depends(get_session),
) -> list[McpCatalogEntryOut]:
    # DB-authoritative like ``api.catalog``: admin catalog reads must reflect
    # committed rows (including tombstones) even when this process's
    # in-process snapshot has not reloaded yet. The snapshot
    # (``get_catalog``) stays on the launch hot path only.
    rows = (
        (await db.execute(select(CatalogEntryRow).where(CatalogEntryRow.deleted.is_(False))))
        .scalars()
        .all()
    )
    return [_catalog_entry_out(entry_from_row(row)) for row in sorted(rows, key=lambda r: r.key)]


async def get_catalog_entry(
    key: str, db: AsyncSession = Depends(get_session)
) -> McpCatalogEntryOut:
    row = (
        await db.execute(
            select(CatalogEntryRow).where(
                CatalogEntryRow.key == key, CatalogEntryRow.deleted.is_(False)
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="catalog entry not found")
    return _catalog_entry_out(entry_from_row(row))
