"""Admin API: MCP (downstream server) management + builtin catalog."""

from __future__ import annotations

import logging
from dataclasses import asdict, replace
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.deps import get_config_store
from mcp_gateway.api.schemas.mcps import (
    McpCatalogEntryOut,
    McpConnectionEventOut,
    McpDiagnosticOut,
    McpIn,
    McpOut,
    McpPreflightOut,
    McpTestOut,
    McpToolOut,
    McpToolsOut,
)
from mcp_gateway.api.services import (
    catalog_entry_out,
    get_manager,
    mcp_cfg,
    mcp_to_out,
)
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db.models import Mcp, McpConnectionEvent, Workspace
from mcp_gateway.db.models import McpCatalogEntry as CatalogEntryRow
from mcp_gateway.db.session import get_session
from mcp_gateway.mcps.catalog import (
    McpCatalogEntry,
    effective_high_privilege,
    entry_config,
    get_catalog,
)
from mcp_gateway.mcps.catalog_store import entry_from_row
from mcp_gateway.mcps.env_secrets import encrypt_env_for_storage
from mcp_gateway.mcps.errors import McpImagePullFailed, McpImageUnavailable
from mcp_gateway.mcps.handle import mcp_slug
from mcp_gateway.mcps.tool_inventory import inventory_page

router = APIRouter(
    prefix="/api/admin/mcps", tags=["admin-mcps"], dependencies=[Depends(require_admin)]
)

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


# -- builtin catalog -----------------------------------------------------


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


@router.get("/catalog", response_model=list[McpCatalogEntryOut])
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


@router.get("/catalog/{key}", response_model=McpCatalogEntryOut)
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


# -- CRUD ----------------------------------------------------------------


@router.get("", response_model=list[McpOut])
async def list_mcps(
    request: Request,
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
) -> list[McpOut]:
    stmt = (
        select(Mcp)
        .where(Mcp.workspace_id == workspace_id)
        .options(selectinload(Mcp.workspace))
        .order_by(Mcp.name)
    )
    mcps = (await db.execute(stmt)).scalars().all()
    return [await mcp_to_out(m, request, with_tools=True) for m in mcps]


@router.post("", status_code=201, response_model=McpOut)
async def create_mcp(
    body: McpIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> McpOut:
    workspace = await db.get(Workspace, body.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    if body.clear_secrets:
        # There is nothing to clear yet; ignoring it would hide a client bug.
        raise HTTPException(status_code=400, detail="clear_secrets is only meaningful on update")

    existing = (
        await db.execute(
            select(Mcp).where(Mcp.name == body.name, Mcp.workspace_id == body.workspace_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="mcp name already exists in workspace")
    await _ensure_slug_available(db, body.workspace_id, body.name)

    entry, cfg = _resolve_cfg(body)
    mcp = Mcp(
        name=body.name,
        description=body.description,
        transport=entry.transport,
        container_json=_snapshot(cfg),
        env=encrypt_env_for_storage(body.env, entry.secret_env, key_provider=store) or None,
        catalog_key=entry.key,
        workspace_id=body.workspace_id,
        persistent=entry.persistent,
        data_path=entry.data_path,
        enabled=body.enabled,
    )
    db.add(mcp)
    await db.commit()
    await db.refresh(mcp)

    await record_audit(
        operation="mcp_created",
        workspace_id=mcp.workspace_id,
        details=details(
            mcp_id=mcp.id,
            mcp_name=mcp.name,
            catalog_key=mcp.catalog_key,
            workspace_id=mcp.workspace_id,
            image=cfg.image_ref(),
            transport=entry.transport,
            enabled=mcp.enabled,
        ),
    )
    await get_manager(request).tick()
    return await mcp_to_out(mcp, request)


@router.get("/{mcp_id}", response_model=McpOut)
async def get_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpOut:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")
    return await mcp_to_out(mcp, request, with_tools=True)


@router.get("/{mcp_id}/events", response_model=list[McpConnectionEventOut])
async def list_mcp_events(
    mcp_id: int,
    db: AsyncSession = Depends(get_session),
    limit: int = 20,
) -> list[McpConnectionEventOut]:
    mcp = await db.get(Mcp, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")
    limit = max(1, min(limit, 100))
    events = (
        (
            await db.execute(
                select(McpConnectionEvent)
                .where(McpConnectionEvent.mcp_id == mcp_id)
                .order_by(desc(McpConnectionEvent.ts), desc(McpConnectionEvent.id))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [McpConnectionEventOut.model_validate(e) for e in events]


@router.get("/{mcp_id}/tools", response_model=McpToolsOut)
async def list_mcp_tools(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
    include_schema: bool = Query(False),
    tool: str | None = Query(None, min_length=1, max_length=200),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> McpToolsOut:
    """Bounded, admin-only inventory of one MCP's downstream tools.

    Reads only this replica's connected handle: never env, headers, container
    config or the downstream session. Descriptions and schemas are untrusted
    upstream text and are bounded before they cross the wire; a not-connected
    MCP is a normal 200 answer with an honest reason, not a transport error.
    """
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    manager = get_manager(request)
    handle = manager.handle(mcp.id)
    # connected_handles() is lease-gated: a handle whose lease moved to
    # another replica can still be connected here with an old tool list.
    if handle is not None and handle.connected and handle not in manager.connected_handles():
        # A replica that lost the lease keeps its old handle until the
        # reconcile tail touches it: never report that stale session as
        # current inventory.
        connected = False
        status = "disabled" if not mcp.enabled else "registered"
        reason = (
            "MCP is disabled by an admin."
            if not mcp.enabled
            else "MCP is owned by another gateway replica; this replica's "
            "handle may be stale. Tool inventory is current only on the lease owner."
        )
        discovered = []
    elif handle is not None and handle.connected:
        connected = True
        status = handle.status
        reason = None
        discovered = sorted(handle.tools, key=lambda item: item.name)
    elif handle is None:
        connected = False
        status = "disabled" if not mcp.enabled else "registered"
        reason = (
            "MCP is disabled by an admin."
            if not mcp.enabled
            else "no running handle on this replica "
            "(MCP not launched here or owned by another replica)"
        )
        discovered = []
    else:
        connected = False
        status = handle.status
        detail = handle.error or handle.diagnostic_message or handle.status
        reason = f"handle not connected (status={handle.status}: {detail})"
        discovered = []

    matching = [item for item in discovered if tool is None or item.name == tool]
    page = matching[offset : offset + limit]

    rows = [
        McpToolOut(**asdict(entry)) for entry in inventory_page(page, include_schema=include_schema)
    ]

    return McpToolsOut(
        mcp_id=mcp.id,
        mcp_name=mcp.name,
        workspace_id=mcp.workspace_id,
        workspace_name=mcp.workspace.name if mcp.workspace else None,
        status=status,
        connected=connected,
        reason=reason,
        total=len(matching),
        returned=len(rows),
        offset=offset,
        schema_included=include_schema,
        schema_truncated=include_schema and any(row.input_schema_truncated for row in rows),
        tools=rows,
    )


@router.put("/{mcp_id}", response_model=McpOut)
async def update_mcp(
    mcp_id: int,
    body: McpIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> McpOut:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")
    if body.workspace_id != mcp.workspace_id:
        raise HTTPException(status_code=400, detail="mcp workspace is immutable")

    clash = (
        await db.execute(
            select(Mcp).where(
                Mcp.name == body.name,
                Mcp.workspace_id == mcp.workspace_id,
                Mcp.id != mcp_id,
            )
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(status_code=409, detail="mcp name already exists in workspace")
    await _ensure_slug_available(db, mcp.workspace_id, body.name, exclude_id=mcp_id)

    entry, cfg = _resolve_cfg(body)
    # Resolved before mutating anything: _merge_env rejects bad clear_secrets.
    merged_env = _merge_env(entry, body, mcp, key_provider=store)
    mcp.name = body.name
    mcp.description = body.description
    mcp.transport = entry.transport
    mcp.container_json = _snapshot(cfg)
    mcp.env = merged_env
    mcp.catalog_key = entry.key
    mcp.persistent = entry.persistent
    mcp.data_path = entry.data_path
    mcp.enabled = body.enabled
    await db.commit()
    await db.refresh(mcp)

    await record_audit(
        operation="mcp_updated",
        workspace_id=mcp.workspace_id,
        details=details(
            mcp_id=mcp.id,
            mcp_name=mcp.name,
            catalog_key=mcp.catalog_key,
            workspace_id=mcp.workspace_id,
            image=cfg.image_ref(),
            transport=entry.transport,
            enabled=mcp.enabled,
        ),
    )
    await get_manager(request).tick()
    return await mcp_to_out(mcp, request)


@router.delete("/{mcp_id}", status_code=204)
async def delete_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    previous_name = mcp.name
    workspace_id = mcp.workspace_id
    # Drop the persistent volume even when this replica does not own the MCP.
    await get_manager(request).delete_runtime(mcp)
    await db.delete(mcp)
    await db.commit()

    await record_audit(
        operation="mcp_deleted",
        workspace_id=workspace_id,
        details=details(mcp_id=mcp_id, mcp_name=previous_name, workspace_id=workspace_id),
    )
    await get_manager(request).tick()


@router.post("/{mcp_id}/preflight", response_model=McpPreflightOut)
async def preflight_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpPreflightOut:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    result = await get_manager(request).preflight_connection(mcp)
    await record_audit(
        operation="mcp_preflight",
        status="ok" if result.ok else "error",
        reason=result.diagnostic.code,
        workspace_id=mcp.workspace_id,
        details=details(
            mcp_id=mcp.id,
            mcp_name=mcp.name,
            diagnostic=result.diagnostic.to_dict(),
        ),
    )
    return McpPreflightOut(
        ok=result.ok,
        diagnostic=McpDiagnosticOut(**result.diagnostic.to_dict()),
        executable_path=result.executable_path,
        started_at=result.started_at,
        finished_at=result.finished_at,
    )


@router.post("/{mcp_id}/test", response_model=McpTestOut)
async def test_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpTestOut:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    manager = get_manager(request)
    try:
        tools, diagnostic = await manager.test_connection(mcp)
        await record_audit(
            operation="mcp_tested",
            status="ok" if diagnostic.status == "ok" else "error",
            reason=diagnostic.code,
            workspace_id=mcp.workspace_id,
            details=details(
                mcp_id=mcp.id,
                mcp_name=mcp.name,
                tool_count=len(tools),
                diagnostic=diagnostic.to_dict(),
            ),
        )
        return McpTestOut(
            ok=diagnostic.status == "ok",
            tools=[t.name for t in tools],
            diagnostic=McpDiagnosticOut(**diagnostic.to_dict()),
        )
    except Exception as exc:  # noqa: BLE001 - probe failure is reported, not raised
        await record_audit(
            operation="mcp_tested",
            status="error",
            reason="exception",
            workspace_id=mcp.workspace_id,
            details=details(mcp_id=mcp.id, mcp_name=mcp.name, error=str(exc)),
        )
        return McpTestOut(
            ok=False,
            tools=[],
            diagnostic=McpDiagnosticOut(
                code="run_failed",
                message=str(exc),
                phase="test",
                status="error",
                executable=mcp_cfg(mcp).image_ref(),
            ),
        )


@router.post("/{mcp_id}/reconnect")
async def reconnect_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> dict:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    manager = get_manager(request)
    if mcp.enabled:
        try:
            await manager.reconnect(mcp)
        except RuntimeError as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "MCP is owned by another gateway replica; "
                    "wait for lease expiry (~30s) or retry from the owning replica"
                ),
            ) from exc
    else:
        handle = manager.handle(mcp_id)
        if handle is not None:
            await manager.disconnect(handle)

    handle = manager.handle(mcp_id)
    new_status = handle.status if handle else "disabled"

    await record_audit(
        operation="mcp_reconnected",
        status="ok" if new_status in ("connecting", "connected") else "error",
        workspace_id=mcp.workspace_id,
        details=details(
            mcp_id=mcp.id,
            mcp_name=mcp.name,
            lifecycle_status=new_status,
        ),
    )
    return {"id": mcp.id, "status": new_status}


@router.post("/{mcp_id}/pull-image")
async def pull_mcp_image(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> dict:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    manager = get_manager(request)
    try:
        image = await manager.pull_image(mcp)
    except McpImageUnavailable as exc:
        logger.exception("mcp image pull unavailable (mcp_id=%s)", mcp_id)
        raise HTTPException(status_code=409, detail="image not available") from exc
    except McpImagePullFailed as exc:
        logger.exception("mcp image pull failed (mcp_id=%s)", mcp_id)
        raise HTTPException(status_code=502, detail="image pull failed") from exc

    await record_audit(
        operation="mcp_image_pulled",
        status="ok",
        workspace_id=mcp.workspace_id,
        details=details(mcp_id=mcp.id, mcp_name=mcp.name, image=image),
    )
    return {"id": mcp.id, "image": image, "status": "pulled"}


@router.get("/{mcp_id}/container-logs")
async def mcp_container_logs(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
    tail: int = 200,
) -> dict:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")

    logs = await get_manager(request).container_logs(mcp_id, tail=tail)
    return {"logs": logs}
