"""Admin API for database-backed MCP catalog management."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.schemas.catalog import (
    CatalogEntryIn,
    CatalogListOut,
    CatalogMutationOut,
    CatalogReloadOut,
    catalog_entry_out,
)
from mcp_gateway.api.services import get_manager
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.models import McpCatalogEntry as CatalogEntryRow
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.catalog import McpCatalogEntry, entry_hash, load_catalog
from mcp_gateway.mcps.catalog_store import (
    CatalogDuplicateError,
    CatalogError,
    CatalogInUseError,
    CatalogNotFoundError,
    CatalogRevisionConflict,
    catalog_store,
    entry_from_row,
)
from mcp_gateway.proxy.audit import details, record_audit

router = APIRouter(
    prefix="/api/admin/mcp-catalog",
    tags=["admin-catalog"],
    dependencies=[Depends(require_admin)],
)

logger = logging.getLogger(__name__)


def _actor(request: Request) -> str:
    return str(getattr(request.state, "admin_user_id", "admin"))


def _drifted(entry: McpCatalogEntry, shipped: dict[str, McpCatalogEntry]) -> bool:
    """Compare the current editable payload with the shipped preset fingerprint."""
    if entry.source != "builtin":
        return False
    default = shipped.get(entry.key)
    return default is not None and entry_hash(entry) != default.seed_hash


def _conflict(exc: CatalogRevisionConflict) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=f"catalog changed concurrently (expected {exc.expected}, current {exc.actual})",
    )


async def _audit(request: Request, operation: str, key: str, **fields: object) -> None:
    await record_audit(
        operation=operation,
        details=details(catalog_key=key, **fields),
    )


@router.get("", response_model=CatalogListOut)
async def list_catalog_entries(
    db: AsyncSession = Depends(get_session),
) -> CatalogListOut:
    shipped = load_catalog()
    rows = (
        (await db.execute(select(CatalogEntryRow).where(CatalogEntryRow.deleted.is_(False))))
        .scalars()
        .all()
    )
    entries = []
    for row in sorted(rows, key=lambda r: r.key):
        entry = entry_from_row(row)
        out = catalog_entry_out(entry)
        out.drifted = _drifted(entry, shipped)
        entries.append(out)
    return CatalogListOut(revision=catalog_store.revision, entries=entries)


@router.post("", response_model=CatalogMutationOut, status_code=201)
async def create_catalog_entry(
    body: CatalogEntryIn,
    request: Request,
    expected_revision: int,
) -> CatalogMutationOut:
    try:
        entry = await catalog_store.create(
            body.model_dump(),
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except CatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except CatalogDuplicateError as exc:
        logger.warning("catalog entry create rejected", exc_info=True)
        raise HTTPException(status_code=409, detail="catalog entry already exists") from exc
    except (CatalogError, ValueError) as exc:
        logger.warning("catalog entry create rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid catalog entry") from exc
    await _audit(request, "catalog_entry_created", entry.key, name=entry.name, image=entry.image)
    await get_manager(request).tick()
    return CatalogMutationOut(revision=catalog_store.revision, key=entry.key)


@router.put("/{key}", response_model=CatalogMutationOut)
async def update_catalog_entry(
    key: str,
    body: CatalogEntryIn,
    request: Request,
    expected_revision: int,
) -> CatalogMutationOut:
    try:
        entry = await catalog_store.update(
            key,
            body.model_dump(),
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except CatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except CatalogNotFoundError as exc:
        logger.warning("catalog entry update rejected", exc_info=True)
        raise HTTPException(status_code=404, detail="catalog entry not found") from exc
    except (CatalogError, ValueError) as exc:
        logger.warning("catalog entry update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid catalog entry") from exc
    await _audit(request, "catalog_entry_updated", key, name=entry.name, image=entry.image)
    await get_manager(request).tick()
    return CatalogMutationOut(revision=catalog_store.revision, key=key)


@router.delete("/{key}", status_code=204)
async def delete_catalog_entry(
    key: str,
    request: Request,
    expected_revision: int,
) -> None:
    try:
        await catalog_store.delete(
            key,
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except CatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except CatalogNotFoundError as exc:
        logger.warning("catalog entry delete rejected", exc_info=True)
        raise HTTPException(status_code=404, detail="catalog entry not found") from exc
    except CatalogInUseError as exc:
        logger.warning("catalog entry delete rejected", exc_info=True)
        raise HTTPException(
            status_code=409,
            detail={
                "code": "catalog_in_use",
                "message": "catalog entry is in use and cannot be deleted",
                "blockers": exc.blockers,
            },
        ) from exc
    except CatalogError as exc:
        logger.warning("catalog entry delete rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid catalog entry") from exc
    await _audit(request, "catalog_entry_deleted", key)
    await get_manager(request).tick()


@router.post("/reload", response_model=CatalogReloadOut)
async def reload_catalog(request: Request) -> CatalogReloadOut:
    await catalog_store.reload()
    await get_manager(request).tick()
    return CatalogReloadOut(revision=catalog_store.revision)
