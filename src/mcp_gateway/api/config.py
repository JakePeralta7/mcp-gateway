"""Admin API for database-backed application configuration.

All values come from ``app_config`` / ``app_secrets`` — never from environment
variables at request time. Secret values are write-only: reads return metadata
and a masked hint, rotation is audited, and plaintext is never serialized.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config_registry import CONFIG_SPECS, SECRET_KEYS, sections
from mcp_gateway.config_store import (
    ConfigError,
    ConfigRevisionConflict,
    ConfigStore,
)
from mcp_gateway.db.models import AppConfig, AppSecret
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.audit import AuditContext, details, record_audit

router = APIRouter(
    prefix="/api/admin/config",
    tags=["admin-config"],
    dependencies=[Depends(require_admin)],
)


class ConfigEntryOut(BaseModel):
    key: str
    value: Any | None
    effective_value: Any | None = None
    type: str
    section: str
    description: str
    secret: bool
    restart_required: bool
    ui_hidden: bool = False
    pending_restart: bool = False
    choices: list[str] | None = None
    minimum: float | None = None
    maximum: float | None = None
    exclusive_minimum: bool = False
    revision: int
    updated_at: str | None = None
    updated_by: str | None = None
    configured: bool = True
    hint: str | None = None


class ConfigListOut(BaseModel):
    revision: int
    sections: list[str]
    entries: list[ConfigEntryOut]


class ConfigUpdateIn(BaseModel):
    changes: dict[str, Any]
    expected_revision: int


class ConfigUpdateOut(BaseModel):
    revision: int
    applied: list[str]
    applied_now: list[str]
    restart_required: list[str]


class SecretUpdateIn(BaseModel):
    value: str
    expected_revision: int


class ReloadOut(BaseModel):
    revision: int


def _actor(request: Request) -> str:
    return str(getattr(request.state, "admin_user_id", "admin"))


def _ctx(request: Request) -> AuditContext:
    return AuditContext.from_request(
        request, actor_type="admin", actor_id=_actor(request)
    )


async def _audit(
    request: Request, operation: str, **fields: Any
) -> None:
    await record_audit(ctx=_ctx(request), operation=operation, details=details(**fields))


def _constraints(spec: Any) -> dict[str, Any]:
    """Editor-facing validation metadata from the config registry."""
    return {
        "minimum": spec.minimum,
        "maximum": spec.maximum,
        "exclusive_minimum": spec.exclusive_minimum,
    }


def _pending_restart(store: ConfigStore, key: str, spec: Any) -> bool:
    # Single source of truth for desired vs applied; it also normalises optional
    # values that are stored as "" but exposed to legacy consumers as None.
    return store.pending_restart(key)


def _update_out(revision: int, keys: list[str], store: ConfigStore) -> ConfigUpdateOut:
    restart_required = [key for key in keys if CONFIG_SPECS[key].restart_required]
    applied_now = [key for key in keys if key not in restart_required]
    return ConfigUpdateOut(
        revision=revision,
        applied=keys,
        applied_now=applied_now,
        restart_required=restart_required,
    )


@router.get("", response_model=ConfigListOut)
async def list_config(db: AsyncSession = Depends(get_session)) -> ConfigListOut:
    """List all config keys with current values (secrets masked)."""
    store = ConfigStore.instance()
    config_rows = {
        row.key: row for row in (await db.execute(select(AppConfig))).scalars().all()
    }
    secret_rows = {
        row.key: row for row in (await db.execute(select(AppSecret))).scalars().all()
    }
    entries: list[ConfigEntryOut] = []
    for key, spec in CONFIG_SPECS.items():
        if spec.secret:
            row = secret_rows.get(key)
            entries.append(
                ConfigEntryOut(
                    key=key,
                    value=None,
                    effective_value=None,
                    type=spec.type,
                    section=spec.section,
                    description=spec.description,
                    secret=True,
                    restart_required=spec.restart_required,
                    ui_hidden=spec.ui_hidden,
                    pending_restart=_pending_restart(store, key, spec),
                    **_constraints(spec),
                    revision=row.revision if row else 0,
                    updated_at=row.updated_at.isoformat() if row else None,
                    updated_by=row.updated_by if row else None,
                    configured=row is not None,
                    hint=row.hint if row else None,
                )
            )
        else:
            row = config_rows.get(key)
            entries.append(
                ConfigEntryOut(
                    key=key,
                    value=store.get(key) if store.loaded else spec.default,
                    effective_value=(
                        store.get_effective(key, spec.default)
                        if store.loaded
                        else spec.default
                    ),
                    type=spec.type,
                    section=spec.section,
                    description=spec.description,
                    secret=False,
                    restart_required=spec.restart_required,
                    ui_hidden=spec.ui_hidden,
                    pending_restart=_pending_restart(store, key, spec),
                    **_constraints(spec),
                    choices=list(spec.choices) if spec.choices else None,
                    revision=row.revision if row else 0,
                    updated_at=row.updated_at.isoformat() if row else None,
                    updated_by=row.updated_by if row else None,
                    configured=row is not None,
                )
            )
    return ConfigListOut(
        revision=store.revision, sections=sections(), entries=entries
    )


@router.get("/secrets", response_model=list[ConfigEntryOut])
async def list_secrets(db: AsyncSession = Depends(get_session)) -> list[ConfigEntryOut]:
    """List secret metadata only — no values are ever returned."""
    store = ConfigStore.instance()
    rows = {row.key: row for row in (await db.execute(select(AppSecret))).scalars().all()}
    result: list[ConfigEntryOut] = []
    for key in SECRET_KEYS:
        spec = CONFIG_SPECS[key]
        row = rows.get(key)
        result.append(
            ConfigEntryOut(
                key=key,
                value=None,
                effective_value=None,
                type=spec.type,
                section=spec.section,
                description=spec.description,
                secret=True,
                restart_required=spec.restart_required,
                ui_hidden=spec.ui_hidden,
                pending_restart=_pending_restart(store, key, spec),
                **_constraints(spec),
                revision=row.revision if row else 0,
                updated_at=row.updated_at.isoformat() if row else None,
                updated_by=row.updated_by if row else None,
                configured=row is not None,
                hint=row.hint if row else None,
            )
        )
    return result


@router.put("", response_model=ConfigUpdateOut)
async def update_config(
    body: ConfigUpdateIn,
    request: Request,
) -> ConfigUpdateOut:
    """Validate and atomically update one or more non-secret config keys."""
    store = ConfigStore.instance()
    for key in body.changes:
        spec = CONFIG_SPECS.get(key)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"unknown config key: {key}")
        if spec.secret:
            raise HTTPException(
                status_code=400, detail=f"{key} is a secret; use /config/secrets/{key}"
            )

    before = {key: store.get(key) for key in body.changes}
    try:
        revision = await store.update(
            body.changes,
            expected_revision=body.expected_revision,
            actor=_actor(request),
        )
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (expected {exc.expected}, current {exc.actual})",
        ) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await _audit(
        request,
        "config_updated",
        keys=list(body.changes),
        old_values={k: str(v) for k, v in before.items()},
        new_values={k: str(v) for k, v in body.changes.items()},
        revision=revision,
    )
    return _update_out(revision, list(body.changes), store)


@router.put("/secrets/{key}", response_model=ConfigUpdateOut)
async def set_secret(
    key: str,
    body: SecretUpdateIn,
    request: Request,
) -> ConfigUpdateOut:
    """Set or rotate an encrypted secret. The value is write-only."""
    if key not in SECRET_KEYS:
        raise HTTPException(status_code=404, detail="unknown secret key")
    store = ConfigStore.instance()
    try:
        revision = await store.update(
            {key: body.value},
            expected_revision=body.expected_revision,
            actor=_actor(request),
        )
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (expected {exc.expected}, current {exc.actual})",
        ) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Never log the value — only the key, who rotated it, and whether it is set.
    await _audit(
        request,
        "config_secret_rotated",
        setting_key=key,
        configured=bool(body.value),
        revision=revision,
    )
    return _update_out(revision, [key], store)


@router.delete("/secrets/{key}", response_model=ConfigUpdateOut)
async def clear_secret(
    key: str,
    request: Request,
    expected_revision: int,
) -> ConfigUpdateOut:
    """Remove a secret. Downstream consumers fall back to generated/empty values."""
    if key not in SECRET_KEYS:
        raise HTTPException(status_code=404, detail="unknown secret key")
    store = ConfigStore.instance()
    try:
        revision = await store.delete_secret(
            key,
            expected_revision=expected_revision,
            actor=_actor(request),
        )
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (expected {exc.expected}, current {exc.actual})",
        ) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _audit(
        request, "config_secret_rotated", setting_key=key, configured=False, revision=revision
    )
    return _update_out(revision, [key], store)


@router.post("/reload", response_model=ReloadOut)
async def reload_config(request: Request) -> ReloadOut:
    """Force this replica to reload config from the database."""
    store = ConfigStore.instance()
    await store.reload()
    await _audit(request, "config_reloaded", revision=store.revision)
    return ReloadOut(revision=store.revision)
