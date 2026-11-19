"""Admin API: runtime settings management."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.db.models import AppSetting
from mcp_gateway.db.session import get_session

router = APIRouter(
    prefix="/api/admin/settings",
    tags=["admin-settings"],
    dependencies=[Depends(require_admin)],
)


class SettingOut(BaseModel):
    key: str
    value: str
    created_at: str
    updated_at: str


class SettingIn(BaseModel):
    value: str


# Runtime settings that can be configured via the admin UI
# Key -> (description, default_value, validator_fn)
RUNTIME_SETTINGS: dict[str, tuple[str, str, Callable[[str], bool] | None]] = {
    "rbac_cache_ttl": (
        "Grant cache TTL in seconds (default: 300)",
        "300",
        lambda v: int(v) > 0,
    ),
    "db_retry_max_attempts": (
        "Max retry attempts for transient DB errors (default: 3)",
        "3",
        lambda v: int(v) > 0,
    ),
    "db_retry_base_delay_ms": (
        "Base delay for DB retry exponential backoff in milliseconds (default: 100)",
        "100",
        lambda v: int(v) > 0,
    ),
    "db_retry_max_delay_ms": (
        "Max delay for DB retry exponential backoff in milliseconds (default: 5000)",
        "5000",
        lambda v: int(v) > 0,
    ),
}


@router.get("", response_model=list[SettingOut])
async def list_settings(db: AsyncSession = Depends(get_session)) -> list[SettingOut]:
    """List all runtime settings with their current values."""
    result = []
    for key, (_desc, default, _) in RUNTIME_SETTINGS.items():
        row = await db.execute(select(AppSetting).where(AppSetting.key == key))
        setting = row.scalar_one_or_none()
        value = setting.value if setting else default
        result.append(
            SettingOut(
                key=key,
                value=value,
                created_at=setting.created_at.isoformat() if setting else "",
                updated_at=setting.updated_at.isoformat() if setting else "",
            )
        )
    return result


@router.get("/{key}", response_model=SettingOut)
async def get_setting(key: str, db: AsyncSession = Depends(get_session)) -> SettingOut:
    """Get a specific runtime setting."""
    if key not in RUNTIME_SETTINGS:
        raise HTTPException(status_code=404, detail="setting not found")
    desc, default, _ = RUNTIME_SETTINGS[key]
    row = await db.execute(select(AppSetting).where(AppSetting.key == key))
    setting = row.scalar_one_or_none()
    value = setting.value if setting else default
    return SettingOut(
        key=key,
        value=value,
        created_at=setting.created_at.isoformat() if setting else "",
        updated_at=setting.updated_at.isoformat() if setting else "",
    )


@router.put("/{key}", response_model=SettingOut)
async def update_setting(
    key: str,
    body: SettingIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> SettingOut:
    """Update a runtime setting."""
    if key not in RUNTIME_SETTINGS:
        raise HTTPException(status_code=404, detail="setting not found")

    _desc, default, validator = RUNTIME_SETTINGS[key]
    value = body.value.strip()
    if validator and not validator(value):
        raise HTTPException(status_code=400, detail=f"invalid value for {key}")

    row = await db.execute(select(AppSetting).where(AppSetting.key == key))
    setting = row.scalar_one_or_none()
    # Capture the value before mutation: the audit row must record the real
    # before/after transition, not the new value twice.
    old_value = setting.value if setting else default
    if setting:
        setting.value = value
    else:
        setting = AppSetting(key=key, value=value)
        db.add(setting)

    await db.commit()
    await db.refresh(setting)

    # Audit log
    from mcp_gateway.proxy.audit import AuditContext, details, record_audit

    ctx = AuditContext.from_request(
        request, actor_type="admin", actor_id=str(request.state.admin_user_id)
    )
    await record_audit(
        ctx=ctx,
        operation="setting_updated",
        details=details(setting_key=key, old_value=old_value, new_value=value),
    )

    return SettingOut(
        key=setting.key,
        value=setting.value,
        created_at=setting.created_at.isoformat(),
        updated_at=setting.updated_at.isoformat(),
    )