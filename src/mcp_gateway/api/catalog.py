"""Admin API for database-backed MCP catalog management."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.schemas.catalog import (
    CatalogEntryIn,
    CatalogListOut,
    CatalogMutationOut,
    CatalogPreflightOut,
    CatalogPromoteOut,
    CatalogReloadOut,
    CatalogRevisionDetailOut,
    CatalogRevisionListOut,
    CatalogRevisionOut,
    catalog_entry_out,
)
from mcp_gateway.api.services import get_manager
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.models import McpCatalogEntry as CatalogEntryRow
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.catalog import McpCatalogEntry, entry_hash, load_catalog
from mcp_gateway.mcps.catalog_store import (
    CatalogDuplicateError,
    CatalogError,
    CatalogInUseError,
    CatalogNotFoundError,
    CatalogPreflightError,
    CatalogPromoteConflict,
    CatalogRevisionConflict,
    CatalogRevisionInfo,
    CatalogRevisionNotFoundError,
    PromoteOutcome,
    ToolMapProvider,
    catalog_store,
    entry_from_row,
)

if TYPE_CHECKING:
    from mcp_gateway.mcps.manager import McpManager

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
        drifted = _drifted(entry, shipped)
        entries.append(catalog_entry_out(entry, with_metadata=True, drifted=drifted))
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


def _revision_out(info: CatalogRevisionInfo) -> CatalogRevisionOut:
    return CatalogRevisionOut(
        id=info.id,
        content_hash=info.content_hash,
        source=info.source,
        state=info.state,
        created_at=info.created_at,
        promoted_at=info.promoted_at,
        hitl_recheck_status=info.hitl_recheck_status,
        hitl_recheck_at=info.hitl_recheck_at,
        hitl_recheck_report=info.hitl_recheck_report,
    )


def _promote_out(
    outcome: PromoteOutcome, recheck: CatalogRevisionInfo | None = None
) -> CatalogPromoteOut:
    return CatalogPromoteOut(
        revision_id=outcome.revision_id,
        content_hash=outcome.content_hash,
        state=outcome.state,
        promoted_revision_id=outcome.promoted_revision_id,
        previous_promoted_revision_id=outcome.previous_promoted_revision_id,
        revision=outcome.catalog_revision,
        hitl_recheck_status=(
            recheck.hitl_recheck_status if recheck else outcome.hitl_recheck_status
        ),
        hitl_recheck_at=recheck.hitl_recheck_at if recheck else outcome.hitl_recheck_at,
        hitl_recheck_report=(
            recheck.hitl_recheck_report if recheck else outcome.hitl_recheck_report
        ),
    )


# --- HITL re-check completion (T25b) ---------------------------------------
# The promote is already applied when these run (detection + guidance, by
# design). After the manager tick, affected handles either stay connected
# (desired state unchanged), reconnect (status connecting/failed until the
# new connect finalizes its tool list), or are absent on this replica.
# We poll briefly and synchronously; anything still in flight gets a
# background follow-up with a longer bound, and a still-unsettled handle at
# that bound is recorded unavailable with its last reason -- a re-check is
# never left silently pending by this path.

_RECHECK_SYNC_WAIT_S = 10.0
_RECHECK_BG_WAIT_S = 120.0
_RECHECK_POLL_S = 0.25

_recheck_tasks: set[asyncio.Task[None]] = set()


def _tool_map_provider(manager: McpManager) -> ToolMapProvider | None:
    """Manager capture seam for the store, or None when unavailable."""
    capture = getattr(manager, "capture_tool_map", None)
    return cast(ToolMapProvider, capture) if callable(capture) else None


def _unavailable_post_maps(
    manager: McpManager, mcp_ids: list[int]
) -> dict[int, tuple[dict[str, str] | None, str | None]]:
    capture = getattr(manager, "capture_tool_map", None)
    maps: dict[int, tuple[dict[str, str] | None, str | None]] = {}
    for mcp_id in mcp_ids:
        if callable(capture):
            try:
                maps[mcp_id] = cast(Any, capture)(mcp_id)
                continue
            except Exception:  # noqa: BLE001 - fall through to the generic reason
                pass
        maps[mcp_id] = (None, "manager tool capture unavailable on this replica")
    return maps


async def _capture_post_maps(
    manager: McpManager, mcp_ids: list[int], *, timeout_s: float
) -> dict[int, tuple[dict[str, str] | None, str | None]] | None:
    """Poll affected handles until settled; None when the bound expires."""
    if not mcp_ids:
        return {}
    handle_fn = getattr(manager, "handle", None)
    capture = getattr(manager, "capture_tool_map", None)
    if not callable(handle_fn) or not callable(capture):
        return {
            mcp_id: (None, "manager tool capture unavailable on this replica") for mcp_id in mcp_ids
        }
    resolved: dict[int, tuple[dict[str, str] | None, str | None]] = {}
    pending = set(mcp_ids)
    deadline = time.monotonic() + timeout_s
    while pending:
        for mcp_id in list(pending):
            handle = handle_fn(mcp_id)
            if handle is None:
                # Reconcile creates handles synchronously for owned MCPs,
                # so absence right after the tick is a settled answer:
                # not launched here / owned by another replica.
                resolved[mcp_id] = (
                    None,
                    "no running handle on this replica after reconcile "
                    "(not owned here or never launched)",
                )
                pending.discard(mcp_id)
            elif getattr(handle, "connected", False):
                resolved[mcp_id] = capture(mcp_id)
                pending.discard(mcp_id)
            # connecting / failed / stopped: a reconnect may still land;
            # keep polling until the bound.
        if not pending:
            return resolved
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(_RECHECK_POLL_S)
    return resolved


async def _finalize_recheck(
    manager: McpManager,
    revision_id: int,
    *,
    timeout_s: float,
    schedule_background: bool,
) -> CatalogRevisionInfo | None:
    """Settle a pending re-check if possible; None means still pending."""
    info = await catalog_store.get_revision(revision_id)
    if info is None or info.hitl_recheck_status != "pending":
        return info
    mcp_ids = [
        int(m["mcp_id"])
        for m in info.hitl_recheck_report.get("mcps", [])
        if isinstance(m, dict) and m.get("mcp_id") is not None
    ]
    post_maps = await _capture_post_maps(manager, mcp_ids, timeout_s=timeout_s)
    if post_maps is None:
        if schedule_background:
            _schedule_recheck_background(manager, revision_id)
        return None
    return await catalog_store.complete_recheck(revision_id, post_maps)


def _schedule_recheck_background(manager: McpManager, revision_id: int) -> None:
    task = asyncio.create_task(_recheck_background(manager, revision_id))
    _recheck_tasks.add(task)
    task.add_done_callback(_recheck_tasks.discard)


async def _recheck_background(manager: McpManager, revision_id: int) -> None:
    try:
        info = await _finalize_recheck(
            manager, revision_id, timeout_s=_RECHECK_BG_WAIT_S, schedule_background=False
        )
        if info is None:
            # Bound exhausted with handles still unsettled: record the
            # attempt as unavailable (with each capture's last reason)
            # rather than leaving the re-check pending forever.
            pending_info = await catalog_store.get_revision(revision_id)
            if pending_info is not None and pending_info.hitl_recheck_status == "pending":
                mcp_ids = [
                    int(m["mcp_id"])
                    for m in pending_info.hitl_recheck_report.get("mcps", [])
                    if isinstance(m, dict) and m.get("mcp_id") is not None
                ]
                await catalog_store.complete_recheck(
                    revision_id, _unavailable_post_maps(manager, mcp_ids)
                )
    except Exception:  # noqa: BLE001 - background completion must not crash the loop
        logger.warning(
            "background HITL re-check completion failed for revision %s",
            revision_id,
            exc_info=True,
        )


def _preflight_http_error(exc: CatalogPreflightError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "code": "catalog_preflight_failed",
            "message": "catalog revision preflight failed; live catalog untouched",
            "errors": exc.errors,
        },
    )


@router.get("/revisions", response_model=CatalogRevisionListOut)
async def list_catalog_revisions() -> CatalogRevisionListOut:
    infos, promoted_id, previous_id = await catalog_store.list_revisions()
    return CatalogRevisionListOut(
        revisions=[_revision_out(info) for info in infos],
        promoted_revision_id=promoted_id,
        previous_promoted_revision_id=previous_id,
    )


@router.get("/revisions/{revision_id}", response_model=CatalogRevisionDetailOut)
async def get_catalog_revision(revision_id: int) -> CatalogRevisionDetailOut:
    info = await catalog_store.get_revision(revision_id)
    if info is None:
        raise HTTPException(status_code=404, detail="catalog revision not found")
    return CatalogRevisionDetailOut(
        **_revision_out(info).model_dump(),
        snapshot=info.snapshot,
        preflight=CatalogPreflightOut(
            ok=not info.preflight_errors,
            errors=info.preflight_errors,
            diff=info.diff,
            hitl_impact=info.hitl_impact,
        ),
        diff=info.current_diff,
        current_promoted_revision_id=info.current_promoted_revision_id,
    )


@router.post("/revisions/rollback", response_model=CatalogPromoteOut)
async def rollback_catalog_revision(
    request: Request,
    expected_revision: int,
    expected_promoted_revision_id: int | None = None,
) -> CatalogPromoteOut:
    manager = get_manager(request)
    try:
        outcome = await catalog_store.rollback(
            actor=_actor(request),
            expected_revision=expected_revision,
            expected_promoted_revision_id=expected_promoted_revision_id,
            tool_map_provider=_tool_map_provider(manager),
        )
    except CatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except CatalogPromoteConflict as exc:
        raise HTTPException(
            status_code=409, detail="promoted catalog revision changed concurrently"
        ) from exc
    except CatalogPreflightError as exc:
        raise _preflight_http_error(exc) from exc
    except CatalogError as exc:
        logger.warning("catalog rollback rejected", exc_info=True)
        raise HTTPException(
            status_code=409,
            detail="no previous promoted catalog revision to roll back to",
        ) from exc
    await _audit(
        request,
        "catalog_revision_rolled_back",
        str(outcome.revision_id),
        content_hash=outcome.content_hash,
    )
    await manager.tick()
    recheck = await _finalize_recheck(
        manager, outcome.revision_id, timeout_s=_RECHECK_SYNC_WAIT_S, schedule_background=True
    )
    return _promote_out(outcome, recheck)


@router.post("/revisions/{revision_id}/promote", response_model=CatalogPromoteOut)
async def promote_catalog_revision(
    revision_id: int,
    request: Request,
    expected_revision: int,
    expected_promoted_revision_id: int | None = None,
) -> CatalogPromoteOut:
    manager = get_manager(request)
    try:
        outcome = await catalog_store.promote(
            revision_id,
            actor=_actor(request),
            expected_revision=expected_revision,
            expected_promoted_revision_id=expected_promoted_revision_id,
            tool_map_provider=_tool_map_provider(manager),
        )
    except CatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except CatalogRevisionNotFoundError as exc:
        raise HTTPException(status_code=404, detail="catalog revision not found") from exc
    except CatalogPromoteConflict as exc:
        raise HTTPException(
            status_code=409, detail="promoted catalog revision changed concurrently"
        ) from exc
    except CatalogPreflightError as exc:
        raise _preflight_http_error(exc) from exc
    except CatalogError as exc:
        logger.warning("catalog revision promote rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid catalog revision") from exc
    await _audit(
        request,
        "catalog_revision_promoted",
        str(revision_id),
        content_hash=outcome.content_hash,
    )
    await manager.tick()
    recheck = await _finalize_recheck(
        manager, outcome.revision_id, timeout_s=_RECHECK_SYNC_WAIT_S, schedule_background=True
    )
    return _promote_out(outcome, recheck)


@router.post("/reload", response_model=CatalogReloadOut)
async def reload_catalog(request: Request) -> CatalogReloadOut:
    await catalog_store.reload()
    await get_manager(request).tick()
    return CatalogReloadOut(revision=catalog_store.revision)
