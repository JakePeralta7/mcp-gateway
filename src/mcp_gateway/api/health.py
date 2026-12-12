"""Health endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from mcp_gateway.auth.dependencies import require_admin

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/debug/ping")
async def debug_ping() -> dict:
    return {"status": "ok"}


@router.get("/api/health")
async def health(request: Request, _admin=Depends(require_admin)) -> dict:
    manager = request.app.state.manager
    return {
        "status": "ok",
        "mcps": manager.status_all(),
    }
