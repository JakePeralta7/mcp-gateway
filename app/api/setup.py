"""First-run setup wizard API.

The wizard itself lives in the admin UI. These endpoints expose only the state
needed to route the operator (admin created? setup finished?) and a guarded way
to mark setup complete after required settings have been saved in the DB.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_config_store, get_runtime_snapshot
from app.api.schemas.setup import CompleteSetupIn, CompleteSetupOut, SetupStatusOut
from app.audit.record import details, record_audit
from app.auth.dependencies import require_admin
from app.config_reader import RuntimeSnapshot
from app.config_store import ConfigError, ConfigRevisionConflict, ConfigStore
from app.db.models import AdminUser
from app.db.session import get_session

router = APIRouter(prefix="/api/setup", tags=["setup"])

logger = logging.getLogger(__name__)


@router.get("/status", response_model=SetupStatusOut)
async def setup_status(
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SetupStatusOut:
    count = (await db.execute(select(func.count(AdminUser.id)))).scalar_one()
    return SetupStatusOut(
        needs_admin=count == 0,
        setup_completed=(
            bool(snapshot.get("setup_completed", False)) if snapshot.loaded else False
        ),
    )


@router.post("/complete", response_model=CompleteSetupOut, dependencies=[Depends(require_admin)])
async def complete_setup(
    request: Request,
    body: CompleteSetupIn,
    store: ConfigStore = Depends(get_config_store),
) -> CompleteSetupOut:
    """Validate the whole config snapshot and mark the first-run wizard complete."""
    try:
        store.validate_current()
    except ConfigError as exc:
        logger.warning("setup completion rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid configuration") from exc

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
        logger.warning("setup completion rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid configuration") from exc

    await record_audit(
        operation="setup_completed",
        details=details(revision=revision),
    )
    return CompleteSetupOut(revision=revision)
