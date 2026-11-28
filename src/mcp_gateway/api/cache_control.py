"""Admin API: gateway tool-call cache control (scoped per workspace)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import AuditContext, details, record_audit

router = APIRouter(
    prefix="/api/admin/cache", tags=["admin-cache"], dependencies=[Depends(require_admin)]
)


@router.get("")
async def cache_stats(request: Request, workspace_id: int = Query(..., ge=1)) -> dict:
    cache = request.app.state.tool_cache
    return {
        "entries": cache.size(scope=workspace_id),
        **cache.stats(scope=workspace_id),
    }


@router.delete("")
async def flush_cache(
    request: Request,
    workspace_id: int = Query(..., ge=1),
    db: AsyncSession = Depends(get_session),
) -> dict:
    cache = request.app.state.tool_cache
    cleared = await cache.clear(scope=workspace_id)
    await record_audit(
        ctx=AuditContext.from_request(
            request,
            actor_type="admin",
            actor_id=str(getattr(request.state, "admin_user_id", None)),
        ),
        operation="cache_flushed",
        status="ok",
        workspace_id=workspace_id,
        details=details(cache_entries=cleared),
    )
    return {"cleared": cleared}
