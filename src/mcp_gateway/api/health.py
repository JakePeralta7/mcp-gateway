"""Health endpoints.

``/healthz`` is liveness only: it answers as long as the process is up and
never touches dependencies, so a dead database cannot make an orchestrator
restart-loop an otherwise healthy process. ``/readyz`` is readiness: it
additionally pings the database and checks the MCP manager has started, and
is what load balancers should gate traffic on.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db import session as db_session

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

_DB_PING_TIMEOUT_SECONDS = 2.0


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request):
    """Unauthenticated readiness probe: DB ping + manager started.

    Returns 503 with a ``reason`` when not ready (``database_unavailable``
    or ``manager_not_started``) so a load balancer can drain this replica
    without killing the process (liveness stays green via /healthz).
    """
    engine = db_session.engine
    if engine is None:
        return JSONResponse(
            {"status": "not_ready", "reason": "database_unavailable"}, status_code=503
        )
    try:
        async def _ping() -> None:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))

        await asyncio.wait_for(_ping(), timeout=_DB_PING_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - any ping failure means not ready
        logger.warning("readyz database ping failed", exc_info=True)
        return JSONResponse(
            {"status": "not_ready", "reason": "database_unavailable"}, status_code=503
        )
    manager = getattr(request.app.state, "manager", None)
    if manager is None or not getattr(manager, "started", False):
        return JSONResponse(
            {"status": "not_ready", "reason": "manager_not_started"}, status_code=503
        )
    return {"status": "ready"}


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
