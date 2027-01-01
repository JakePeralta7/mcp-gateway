"""Admin API: MCP diagnostics, tool inventory, and lifecycle operations."""

from __future__ import annotations

import logging
from dataclasses import asdict

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.mcps_support import _load_mcp
from app.api.schemas.mcps import (
    McpConnectionEventOut,
    McpDiagnosticOut,
    McpPreflightOut,
    McpTestOut,
    McpToolOut,
    McpToolsOut,
)
from app.api.services import get_manager, mcp_cfg
from app.audit.record import details, record_audit
from app.db.models import Mcp, McpConnectionEvent
from app.db.session import get_session
from app.mcps.errors import McpImagePullFailed, McpImageUnavailable
from app.mcps.tool_inventory import inventory_page

logger = logging.getLogger(__name__)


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
