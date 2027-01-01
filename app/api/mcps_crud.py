"""Admin API: MCP CRUD endpoints."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_config_store
from app.api.mcps_support import (
    _ensure_slug_available,
    _load_mcp,
    _merge_env,
    _resolve_cfg,
    _snapshot,
)
from app.api.schemas.mcps import McpIn, McpOut
from app.api.services import get_manager, mcp_to_out
from app.audit.record import details, record_audit
from app.config_store import ConfigStore
from app.db.models import Mcp, Workspace
from app.db.session import get_session
from app.mcps.env_secrets import encrypt_env_for_storage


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


async def get_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpOut:
    mcp = await _load_mcp(db, mcp_id)
    if mcp is None:
        raise HTTPException(status_code=404, detail="mcp not found")
    return await mcp_to_out(mcp, request, with_tools=True)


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
