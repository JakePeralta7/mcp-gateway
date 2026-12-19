"""Compatibility API for the four original runtime settings.

New deployments should use :mod:`mcp_gateway.api.config`. This router keeps the
old UI/API shape while reading and writing the same DB-backed store, so there
is exactly one source of truth.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.deps import get_config_store, get_runtime_snapshot
from mcp_gateway.api.schemas.settings import SettingIn, SettingOut
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config_reader import ConfigReader, RuntimeSnapshot
from mcp_gateway.config_registry import CONFIG_SPECS
from mcp_gateway.config_store import ConfigError, ConfigRevisionConflict, ConfigStore
from mcp_gateway.db.models import AppConfig
from mcp_gateway.db.session import get_session

router = APIRouter(
    prefix="/api/admin/settings",
    tags=["admin-settings"],
    dependencies=[Depends(require_admin)],
)

logger = logging.getLogger(__name__)


# Keys are kept for backwards compatibility with the original settings page.
RUNTIME_SETTINGS: dict[str, tuple[str, str]] = {
    "rbac_cache_ttl": ("Grant cache TTL in seconds", "30"),
    "db_retry_max_attempts": ("Max retry attempts for transient DB errors", "3"),
    "db_retry_base_delay_ms": ("Base DB retry backoff in milliseconds", "100"),
    "db_retry_max_delay_ms": ("Maximum DB retry backoff in milliseconds", "5000"),
}


def _value(key: str, reader: ConfigReader) -> str:
    return str(reader.get(key, CONFIG_SPECS[key].default))


async def _row(db: AsyncSession, key: str) -> AppConfig | None:
    result = await db.execute(select(AppConfig).where(AppConfig.key == key))
    return result.scalar_one_or_none()


def _out(key: str, row: AppConfig | None, reader: ConfigReader) -> SettingOut:
    return SettingOut(
        key=key,
        value=_value(key, reader),
        created_at=row.created_at.isoformat() if row else "",
        updated_at=row.updated_at.isoformat() if row else "",
    )


def _actor(request: Request) -> str:
    return str(getattr(request.state, "admin_user_id", "admin"))


@router.get("", response_model=list[SettingOut])
async def list_settings(
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> list[SettingOut]:
    """List the legacy runtime settings with their current DB-backed values."""
    return [_out(key, await _row(db, key), snapshot) for key in RUNTIME_SETTINGS]


@router.get("/{key}", response_model=SettingOut)
async def get_setting(
    key: str,
    db: AsyncSession = Depends(get_session),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SettingOut:
    """Get a specific legacy runtime setting."""
    if key not in RUNTIME_SETTINGS:
        raise HTTPException(status_code=404, detail="setting not found")
    return _out(key, await _row(db, key), snapshot)


@router.put("/{key}", response_model=SettingOut)
async def update_setting(
    key: str,
    body: SettingIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SettingOut:
    """Update a legacy runtime setting in the shared DB config store."""
    if key not in RUNTIME_SETTINGS:
        raise HTTPException(status_code=404, detail="setting not found")

    spec = CONFIG_SPECS[key]
    raw = body.value.strip()
    try:
        value = spec.validate(raw)
    except (ValueError, TypeError) as exc:
        logger.warning("setting update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail=f"invalid value for {key}") from exc

    old_value = _value(key, snapshot)
    try:
        await store.update({key: value}, expected_revision=store.revision, actor=_actor(request))
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (current revision {exc.actual})",
        ) from exc
    except ConfigError as exc:
        logger.warning("setting update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid configuration") from exc

    await record_audit(
        operation="setting_updated",
        details=details(setting_key=key, old_value=old_value, new_value=str(value)),
    )
    return _out(key, await _row(db, key), store)
