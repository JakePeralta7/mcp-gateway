"""Admin API: MCP (downstream server) management + builtin catalog.

Facade module: keeps the historical import surface (``router`` and helper
names) stable while the implementation is split by concern.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_config_store
from app.api.mcps_catalog import get_catalog_entry as _get_catalog_entry
from app.api.mcps_catalog import list_catalog_entries as _list_catalog_entries
from app.api.mcps_crud import create_mcp as _create_mcp
from app.api.mcps_crud import delete_mcp as _delete_mcp
from app.api.mcps_crud import get_mcp as _get_mcp
from app.api.mcps_crud import list_mcps as _list_mcps
from app.api.mcps_crud import update_mcp as _update_mcp
from app.api.mcps_ops import list_mcp_events as _list_mcp_events
from app.api.mcps_ops import list_mcp_tools as _list_mcp_tools
from app.api.mcps_ops import mcp_container_logs as _mcp_container_logs
from app.api.mcps_ops import preflight_mcp as _preflight_mcp
from app.api.mcps_ops import pull_mcp_image as _pull_mcp_image
from app.api.mcps_ops import reconnect_mcp as _reconnect_mcp
from app.api.mcps_ops import test_mcp as _test_mcp
from app.api.mcps_support import (
    _catalog_entry_out,
    _ensure_slug_available,
    _load_mcp,
    _merge_env,
    _resolve_cfg,
    _snapshot,
)
from app.api.schemas.mcps import (
    McpCatalogEntryOut,
    McpConnectionEventOut,
    McpIn,
    McpOut,
    McpPreflightOut,
    McpTestOut,
    McpToolsOut,
)
from app.auth.dependencies import require_admin
from app.config_store import ConfigStore
from app.db.session import get_session

router = APIRouter(
    prefix="/api/admin/mcps", tags=["admin-mcps"], dependencies=[Depends(require_admin)]
)


# -- builtin catalog -----------------------------------------------------


@router.get("/catalog", response_model=list[McpCatalogEntryOut])
async def list_catalog_entries(
    db: AsyncSession = Depends(get_session),
) -> list[McpCatalogEntryOut]:
    return await _list_catalog_entries(db=db)


@router.get("/catalog/{key}", response_model=McpCatalogEntryOut)
async def get_catalog_entry(
    key: str, db: AsyncSession = Depends(get_session)
) -> McpCatalogEntryOut:
    return await _get_catalog_entry(key=key, db=db)


# -- CRUD ----------------------------------------------------------------


@router.get("", response_model=list[McpOut])
async def list_mcps(
    request: Request,
    db: AsyncSession = Depends(get_session),
    workspace_id: int = Query(..., ge=1),
) -> list[McpOut]:
    return await _list_mcps(request=request, db=db, workspace_id=workspace_id)


@router.post("", status_code=201, response_model=McpOut)
async def create_mcp(
    body: McpIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> McpOut:
    return await _create_mcp(body=body, request=request, db=db, store=store)


@router.get("/{mcp_id}", response_model=McpOut)
async def get_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpOut:
    return await _get_mcp(mcp_id=mcp_id, request=request, db=db)


@router.put("/{mcp_id}", response_model=McpOut)
async def update_mcp(
    mcp_id: int,
    body: McpIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> McpOut:
    return await _update_mcp(mcp_id=mcp_id, body=body, request=request, db=db, store=store)


@router.delete("/{mcp_id}", status_code=204)
async def delete_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    return await _delete_mcp(mcp_id=mcp_id, request=request, db=db)


# -- diagnostics / lifecycle ---------------------------------------------


@router.get("/{mcp_id}/events", response_model=list[McpConnectionEventOut])
async def list_mcp_events(
    mcp_id: int,
    db: AsyncSession = Depends(get_session),
    limit: int = 20,
) -> list[McpConnectionEventOut]:
    return await _list_mcp_events(mcp_id=mcp_id, db=db, limit=limit)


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
    return await _list_mcp_tools(
        mcp_id=mcp_id,
        request=request,
        db=db,
        include_schema=include_schema,
        tool=tool,
        limit=limit,
        offset=offset,
    )


@router.post("/{mcp_id}/preflight", response_model=McpPreflightOut)
async def preflight_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpPreflightOut:
    return await _preflight_mcp(mcp_id=mcp_id, request=request, db=db)


@router.post("/{mcp_id}/test", response_model=McpTestOut)
async def test_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> McpTestOut:
    return await _test_mcp(mcp_id=mcp_id, request=request, db=db)


@router.post("/{mcp_id}/reconnect")
async def reconnect_mcp(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> dict:
    return await _reconnect_mcp(mcp_id=mcp_id, request=request, db=db)


@router.post("/{mcp_id}/pull-image")
async def pull_mcp_image(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> dict:
    return await _pull_mcp_image(mcp_id=mcp_id, request=request, db=db)


@router.get("/{mcp_id}/container-logs")
async def mcp_container_logs(
    mcp_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
    tail: int = 200,
) -> dict:
    return await _mcp_container_logs(mcp_id=mcp_id, request=request, db=db, tail=tail)


__all__ = [
    "_catalog_entry_out",
    "_ensure_slug_available",
    "_load_mcp",
    "_merge_env",
    "_resolve_cfg",
    "_snapshot",
    "list_mcp_tools",
    "router",
]
