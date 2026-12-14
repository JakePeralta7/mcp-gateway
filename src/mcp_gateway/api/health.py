"""Health endpoints.

``/healthz`` is liveness only: it answers as long as the process is up and
never touches dependencies, so a dead database cannot make an orchestrator
restart-loop an otherwise healthy process. ``/readyz`` is readiness: it
additionally pings the database and checks the MCP manager has started, and
is what load balancers should gate traffic on. Both probes answer
``Cache-Control: no-store``; ``/readyz`` never raises and bounds its
database probe at 2s, reporting dependency failures as a 503 with a
``checks`` map (``ok`` / ``unavailable`` / ``not_configured`` per leg)
instead of hanging or erroring.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db import session as db_session

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

_DB_PING_TIMEOUT_SECONDS = 2.0
_NO_STORE = {"Cache-Control": "no-store"}


@router.get("/healthz")
async def healthz(response: Response) -> dict:
    response.headers.update(_NO_STORE)
    return {"status": "ok"}


async def _database_check() -> str:
    """Return the database leg of ``checks``; never raises."""
    try:
        engine = db_session.engine
        if engine is None:
            return "not_configured"

        async def _ping() -> None:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))

        await asyncio.wait_for(_ping(), timeout=_DB_PING_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - any ping failure means not ready
        logger.warning("readyz database ping failed", exc_info=True)
        return "unavailable"
    return "ok"


def _manager_check(request: Request) -> str:
    """Return the manager leg of ``checks``; never raises."""
    try:
        manager = getattr(request.app.state, "manager", None)
        if manager is None:
            return "not_configured"
        return "ok" if getattr(manager, "started", False) else "unavailable"
    except Exception:  # noqa: BLE001 - a raising probe still means not ready
        logger.warning("readyz manager check failed", exc_info=True)
        return "unavailable"


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Unauthenticated readiness probe: DB ping + manager started.

    Returns 200 ``{"status":"ready","checks":{...}}`` when every leg is
    ``ok`` and 503 with ``{"status":"not_ready","reason":...,"checks":{...}}``
    otherwise (``database_unavailable`` takes precedence over
    ``manager_not_started``, preserving the historical ``reason`` values).
    The database ping is bounded at 2s; the handler never raises, so a load
    balancer can drain this replica without killing the process (liveness
    stays green via /healthz).
    """
    try:
        checks = {
            "database": await _database_check(),
            "manager": _manager_check(request),
        }
    except Exception:  # noqa: BLE001 - last-resort guard: the probe must not raise
        logger.warning("readyz probe failed", exc_info=True)
        checks = {"database": "unavailable", "manager": "unavailable"}
    if checks["database"] == "ok" and checks["manager"] == "ok":
        return JSONResponse({"status": "ready", "checks": checks}, headers=_NO_STORE)
    reason = (
        "database_unavailable" if checks["database"] != "ok" else "manager_not_started"
    )
    return JSONResponse(
        {"status": "not_ready", "reason": reason, "checks": checks},
        status_code=503,
        headers=_NO_STORE,
    )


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
