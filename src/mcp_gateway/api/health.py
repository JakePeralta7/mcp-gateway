"""Health endpoints.

``/healthz`` is liveness only: it answers as long as the process is up and
never touches dependencies, so a dead database cannot make an orchestrator
restart-loop an otherwise healthy process. ``/readyz`` is readiness: it
additionally pings the database, checks the MCP manager has started, and
reports the ClickHouse audit writer's state, and is what load balancers
should gate traffic on. Both probes answer ``Cache-Control: no-store``;
``/readyz`` never raises and bounds its database probe at 2s, reporting
dependency failures as a 503 with a ``checks`` map (``ok`` /
``unavailable`` / ``not_configured`` per leg) instead of hanging or
erroring. The database leg reads an engine injected on ``app.state``
(falling back to the process engine), so tests can exercise it without
patching module internals. The audit leg is state-only (no per-probe
ClickHouse query):
``unavailable`` when the writer is degraded/spooling fails readiness,
while ``not_configured`` (no audit writer installed) does not.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from mcp_gateway.audit.clickhouse import get_writer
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


_ENGINE_MISSING = object()


def _database_engine(request: Request) -> Any:
    """Return the engine the readiness database leg should ping.

    The application lifespan (and tests) inject the configured engine as
    ``app.state.database_engine``; a bare app without that wiring keeps
    pinging the process engine, exactly like ``_audit_check`` falls back to
    the audit-writer singleton. A present-but-``None`` value means no engine
    is configured and must not fall back.
    """
    engine = getattr(request.app.state, "database_engine", _ENGINE_MISSING)
    if engine is _ENGINE_MISSING:
        return db_session.engine
    return engine


async def _database_check(engine: Any) -> str:
    """Return the database leg of ``checks``; never raises."""
    try:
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


_AUDIT_WRITER_MISSING = object()


def _audit_check(request: Request) -> str:
    """Return the audit leg of ``checks``; never raises, never queries.

    ``not_configured`` when no audit writer is installed (the writer is
    fail-open and always constructed by the real lifespan, so this means a
    minimal/test app or a shut-down writer slot) — that verdict does not
    fail readiness. Otherwise the writer's own state verdict applies:
    ``ok`` when healthy, ``unavailable`` when degraded/spooling. An
    ``app.state.audit_writer`` attribute, when present (even ``None``),
    overrides the module singleton so tests can inject a writer without
    touching global state.
    """
    try:
        writer = getattr(request.app.state, "audit_writer", _AUDIT_WRITER_MISSING)
        if writer is _AUDIT_WRITER_MISSING:
            writer = get_writer()
        if writer is None:
            return "not_configured"
        readiness = getattr(writer, "audit_readiness", None)
        if callable(readiness):
            value = readiness()
            return value if value in {"ok", "unavailable", "not_configured"} else "unavailable"
        # Duck-typed writers without audit_readiness: fall back to the
        # client/schema state attributes the real writer maintains.
        if getattr(writer, "_client", None) is None or not getattr(writer, "_schema_ready", False):
            return "unavailable"
        return "ok"
    except Exception:  # noqa: BLE001 - a raising probe still means not ready
        logger.warning("readyz audit check failed", exc_info=True)
        return "unavailable"


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Unauthenticated readiness probe: DB ping + manager started + audit.

    Returns 200 ``{"status":"ready","checks":{...}}`` when the database and
    manager legs are ``ok`` and the audit leg is not ``unavailable``, and
    503 with ``{"status":"not_ready","reason":...,"checks":{...}}``
    otherwise (``database_unavailable`` takes precedence over
    ``manager_not_started`` over ``audit_unavailable``, preserving the
    historical ``reason`` values). An ``audit`` leg of ``not_configured``
    does not fail readiness: ClickHouse audit is fail-open and optional at
    the process level, so a deployment without a writer still serves.
    The database ping is bounded at 2s and the audit leg is a synchronous
    state read, so the handler never hangs or raises (cancellation still
    propagates), and a load balancer can drain this replica without
    killing the process (liveness stays green via /healthz).
    """
    try:
        checks = {
            "database": await _database_check(_database_engine(request)),
            "manager": _manager_check(request),
            "audit": _audit_check(request),
        }
    except Exception:  # noqa: BLE001 - last-resort guard: the probe must not raise
        logger.warning("readyz probe failed", exc_info=True)
        checks = {
            "database": "unavailable",
            "manager": "unavailable",
            "audit": "unavailable",
        }
    if (
        checks["database"] == "ok"
        and checks["manager"] == "ok"
        and checks["audit"] != "unavailable"
    ):
        return JSONResponse({"status": "ready", "checks": checks}, headers=_NO_STORE)
    if checks["database"] != "ok":
        reason = "database_unavailable"
    elif checks["manager"] != "ok":
        reason = "manager_not_started"
    else:
        reason = "audit_unavailable"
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
