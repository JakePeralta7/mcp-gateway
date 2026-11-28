"""First-run setup wizard API.

The wizard itself lives in the admin UI. These endpoints expose only the state
needed to route the operator (admin created? setup finished?) and a guarded way
to mark setup complete after required settings have been saved in the DB.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config_store import (
    ConfigError,
    ConfigRevisionConflict,
    ConfigStore,
)
from mcp_gateway.db.models import AdminUser
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import AuditContext, details, record_audit

router = APIRouter(prefix="/api/setup", tags=["setup"])


class SetupStatusOut(BaseModel):
    needs_admin: bool
    setup_completed: bool


class CompleteSetupIn(BaseModel):
    expected_revision: int


class CompleteSetupOut(BaseModel):
    revision: int


def _store() -> ConfigStore:
    return ConfigStore.instance()


@router.get("/status", response_model=SetupStatusOut)
async def setup_status(db: AsyncSession = Depends(get_session)) -> SetupStatusOut:
    count = (await db.execute(select(func.count(AdminUser.id)))).scalar_one()
    store = _store()
    return SetupStatusOut(
        needs_admin=count == 0,
        setup_completed=bool(store.get("setup_completed", False)) if store.loaded else False,
    )


@router.post("/complete", response_model=CompleteSetupOut, dependencies=[Depends(require_admin)])
async def complete_setup(
    request: Request,
    body: CompleteSetupIn,
) -> CompleteSetupOut:
    """Validate the whole config snapshot and mark the first-run wizard complete."""
    store = _store()
    try:
        store.validate_current()
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    actor = str(getattr(request.state, "admin_user_id", "admin"))
    try:
        revision = await store.update(
            {"setup_completed": True},
            expected_revision=body.expected_revision,
            actor=actor,
        )
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (expected {exc.expected}, current {exc.actual})",
        ) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await record_audit(
        ctx=AuditContext.from_request(request, actor_type="admin", actor_id=actor),
        operation="setup_completed",
        details=details(revision=revision),
    )
    return CompleteSetupOut(revision=revision)
