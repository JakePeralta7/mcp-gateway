"""Admin API for database-backed application configuration.

All values come from ``app_config`` / ``app_secrets`` — never from environment
variables at request time. Secret values are write-only: reads return metadata
and a masked hint, rotation is audited, and plaintext is never serialized.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.deps import get_config_store, get_runtime_snapshot
from mcp_gateway.api.schemas.config import (
    ConfigEntryOut,
    ConfigListOut,
    ConfigUpdateIn,
    ConfigUpdateOut,
    ConfigVisibility,
    ReloadOut,
    SecretUpdateIn,
)
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.config_registry import (
    CONFIG_SPECS,
    SECRET_KEYS,
    SECTION_LABELS,
    section_labels,
    sections,
    wizard_groups,
)
from mcp_gateway.config_store import (
    ConfigError,
    ConfigRevisionConflict,
    ConfigStore,
)
from mcp_gateway.db.models import AppConfig, AppSecret
from mcp_gateway.db.session import get_session

router = APIRouter(
    prefix="/api/admin/config",
    tags=["admin-config"],
    dependencies=[Depends(require_admin)],
)

logger = logging.getLogger(__name__)


def _actor(request: Request) -> str:
    return str(getattr(request.state, "admin_user_id", "admin"))


async def _audit(operation: str, **fields: Any) -> None:
    await record_audit(operation=operation, details=details(**fields))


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


def _entry_out(
    store: ConfigStore,
    spec: Any,
    row: Any,
    *,
    value: Any = None,
    effective_value: Any = None,
    choices: list[str] | None = None,
    hint: str | None = None,
) -> ConfigEntryOut:
    """Build one config view from the registry; never duplicate its metadata."""
    visible_when = spec.visible_when
    return ConfigEntryOut(
        key=spec.key,
        value=value,
        effective_value=effective_value,
        type=spec.type,
        section=spec.section,
        section_label=SECTION_LABELS.get(spec.section, spec.section),
        description=spec.description,
        label=spec.label or spec.key,
        order=spec.order,
        wizard_group=spec.wizard_group,
        visible_when=ConfigVisibility(**visible_when) if visible_when else None,
        ui_group=spec.ui_group,
        ui_group_label=spec.ui_group_label,
        ui_group_order=spec.ui_group_order,
        advanced=spec.advanced,
        # The seed default is not secret material, but keep secret metadata
        # minimal: secrets report configured/hint only.
        default=None if spec.secret else spec.default,
        secret=spec.secret,
        restart_required=spec.restart_required,
        ui_hidden=spec.ui_hidden,
        optional=spec.optional,
        pending_restart=_pending_restart(store, spec.key, spec),
        **_constraints(spec),
        choices=choices,
        revision=row.revision if row else 0,
        updated_at=row.updated_at.isoformat() if row else None,
        updated_by=row.updated_by if row else None,
        configured=row is not None,
        hint=hint,
    )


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
async def list_config(
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> ConfigListOut:
    """List all config keys with current values (secrets masked)."""
    config_rows = {row.key: row for row in (await db.execute(select(AppConfig))).scalars().all()}
    secret_rows = {row.key: row for row in (await db.execute(select(AppSecret))).scalars().all()}
    entries: list[ConfigEntryOut] = []
    for key, spec in CONFIG_SPECS.items():
        if spec.secret:
            row = secret_rows.get(key)
            entries.append(_entry_out(store, spec, row, hint=row.hint if row else None))
        else:
            config_row = config_rows.get(key)
            entries.append(
                _entry_out(
                    store,
                    spec,
                    config_row,
                    value=snapshot.get(key, spec.default) if snapshot.loaded else spec.default,
                    effective_value=(
                        snapshot.get_effective(key, spec.default)
                        if snapshot.loaded
                        else spec.default
                    ),
                    choices=list(spec.choices) if spec.choices else None,
                )
            )
    return ConfigListOut(
        revision=snapshot.revision,
        sections=sections(),
        section_labels=section_labels(),
        wizard_groups=wizard_groups(),
        entries=entries,
    )


@router.get("/secrets", response_model=list[ConfigEntryOut])
async def list_secrets(
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> list[ConfigEntryOut]:
    """List secret metadata only — no values are ever returned."""
    rows = {row.key: row for row in (await db.execute(select(AppSecret))).scalars().all()}
    result: list[ConfigEntryOut] = []
    for key in SECRET_KEYS:
        spec = CONFIG_SPECS[key]
        row = rows.get(key)
        result.append(_entry_out(store, spec, row, hint=row.hint if row else None))
    return result


@router.put("", response_model=ConfigUpdateOut)
async def update_config(
    body: ConfigUpdateIn,
    request: Request,
    store: ConfigStore = Depends(get_config_store),
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> ConfigUpdateOut:
    """Validate and atomically save config values and draft secret changes.

    ``changes`` holds non-secret values; ``secrets`` holds write-only secret
    set/replace (string) or clear (``null``) actions. Both commit together under
    one revision, so the Settings form's save is all-or-nothing.
    """
    for key in body.changes:
        spec = CONFIG_SPECS.get(key)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"unknown config key: {key}")
        if spec.secret:
            raise HTTPException(status_code=400, detail=f"{key} is a secret; use the secrets map")
    for key, value in body.secrets.items():
        spec = CONFIG_SPECS.get(key)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"unknown config key: {key}")
        if not spec.secret:
            raise HTTPException(
                status_code=400, detail=f"{key} is not a secret; use the changes map"
            )
        if value == "":
            raise HTTPException(
                status_code=400,
                detail=f"secret value for {key} cannot be empty; use null to clear it",
            )

    before = {key: snapshot.get(key, CONFIG_SPECS[key].default) for key in body.changes}
    try:
        revision = await store.update(
            body.changes,
            secret_changes=body.secrets,
            expected_revision=body.expected_revision,
            actor=_actor(request),
        )
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (expected {exc.expected}, current {exc.actual})",
        ) from exc
    except ConfigError as exc:
        logger.warning("config update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid configuration") from exc

    if body.changes:
        await _audit(
            "config_updated",
            keys=list(body.changes),
            old_values={k: str(v) for k, v in before.items()},
            new_values={k: str(v) for k, v in body.changes.items()},
            revision=revision,
        )
    # Never log or audit a secret value: only the key and whether it is set.
    for key, value in body.secrets.items():
        await _audit(
            "config_secret_rotated",
            setting_key=key,
            configured=value is not None,
            revision=revision,
        )
    return _update_out(revision, [*body.changes, *body.secrets], store)


@router.put("/secrets/{key}", response_model=ConfigUpdateOut, deprecated=True)
async def set_secret(
    key: str,
    body: SecretUpdateIn,
    request: Request,
    store: ConfigStore = Depends(get_config_store),
) -> ConfigUpdateOut:
    """Set or rotate an encrypted secret immediately (deprecated).

    The Settings UI now saves draft secret changes through ``PUT /api/admin/config``
    (``secrets``), so keep/replace/clear shares the form's discard and leave guard.
    This endpoint stays for non-UI clients and writes outside that draft.
    """
    if key not in SECRET_KEYS:
        raise HTTPException(status_code=404, detail="unknown secret key")
    try:
        revision = await store.update(
            {},
            secret_changes={key: body.value},
            expected_revision=body.expected_revision,
            actor=_actor(request),
        )
    except ConfigRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"config changed concurrently (expected {exc.expected}, current {exc.actual})",
        ) from exc
    except ConfigError as exc:
        logger.warning("config secret update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid configuration") from exc

    # Never log the value — only the key, who rotated it, and whether it is set.
    await _audit(
        "config_secret_rotated",
        setting_key=key,
        configured=bool(body.value),
        revision=revision,
    )
    return _update_out(revision, [key], store)


@router.delete("/secrets/{key}", response_model=ConfigUpdateOut, deprecated=True)
async def clear_secret(
    key: str,
    request: Request,
    expected_revision: int,
    store: ConfigStore = Depends(get_config_store),
) -> ConfigUpdateOut:
    """Remove a secret immediately (deprecated).

    Prefer ``PUT /api/admin/config`` with ``secrets: {key: null}`` so the clear is
    part of the form draft. Kept for non-UI clients; downstream consumers fall
    back to generated/empty values.
    """
    if key not in SECRET_KEYS:
        raise HTTPException(status_code=404, detail="unknown secret key")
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
        logger.warning("config secret clear rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid configuration") from exc
    await _audit("config_secret_rotated", setting_key=key, configured=False, revision=revision)
    return _update_out(revision, [key], store)


@router.post("/reload", response_model=ReloadOut)
async def reload_config(
    request: Request,
    store: ConfigStore = Depends(get_config_store),
) -> ReloadOut:
    """Force this replica to reload config from the database."""
    await store.reload()
    await _audit("config_reloaded", revision=store.revision)
    return ReloadOut(revision=store.revision)
