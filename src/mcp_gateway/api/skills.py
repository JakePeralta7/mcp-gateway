"""Admin API for hosted HTTP skill catalogs."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from mcp_gateway.api.deps import get_runtime_snapshot
from mcp_gateway.api.schemas.skills import (
    SkillCatalogEntryIn,
    SkillCatalogEntryOut,
    SkillCatalogListOut,
    SkillCatalogMutationOut,
    SkillCatalogReloadOut,
    catalog_url,
    skill_catalog_entry_out,
    skill_catalog_out,
)
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config import get_public_base_url
from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.skills.catalog import SkillCatalogError
from mcp_gateway.skills.catalog_store import (
    HostedSkill,
    SkillCatalogManagedError,
    SkillCatalogNotFoundError,
    SkillCatalogRevisionConflict,
    skill_catalog_store,
)

router = APIRouter(
    prefix="/api/admin/skills",
    tags=["admin-skills"],
    dependencies=[Depends(require_admin)],
)

logger = logging.getLogger(__name__)


def _actor(request: Request) -> str:
    return str(getattr(request.state, "admin_user_id", "admin"))


def _conflict(exc: SkillCatalogRevisionConflict) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=(
            f"skill catalog changed concurrently (expected {exc.expected}, current {exc.actual})"
        ),
    )


async def _audit(
    request: Request,
    operation: str,
    entry_id: int,
    *,
    workspace_id: int | None = None,
    **fields: object,
) -> None:
    await record_audit(
        operation=operation,
        workspace_id=workspace_id,
        details=details(skill_catalog_id=entry_id, **fields),
    )


def _mutation(
    entry: HostedSkill,
    *,
    snapshot: RuntimeSnapshot,
    reveal_token: bool = False,
) -> SkillCatalogMutationOut:
    token = entry.catalog_token if reveal_token else None
    return SkillCatalogMutationOut(
        id=entry.id,
        name=entry.name,
        version=entry.version,
        revision=skill_catalog_store.revision,
        workspace_id=entry.workspace_id,
        is_global=entry.is_global,
        catalog_token=token,
        catalog_url=catalog_url(get_public_base_url(snapshot), token) if token else None,
    )


@router.get("", response_model=SkillCatalogListOut)
async def list_skill_catalogs(
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SkillCatalogListOut:
    base_url = get_public_base_url(snapshot)
    entries = [
        await skill_catalog_entry_out(entry, public_base_url=base_url)
        for entry in skill_catalog_store.entries()
    ]
    return SkillCatalogListOut(
        revision=skill_catalog_store.revision,
        entries=entries,
        catalogs=[
            skill_catalog_out(catalog, public_base_url=base_url)
            for catalog in skill_catalog_store.catalogs()
        ],
    )


@router.post("", response_model=SkillCatalogMutationOut, status_code=201)
async def create_skill_catalog(
    body: SkillCatalogEntryIn,
    request: Request,
    expected_revision: int,
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SkillCatalogMutationOut:
    try:
        entry = await skill_catalog_store.create(
            body.model_dump(),
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except SkillCatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except (SkillCatalogError, ValueError) as exc:
        logger.warning("skill catalog create rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid skill catalog entry") from exc
    await _audit(
        request,
        "skill_catalog_created",
        entry.id,
        workspace_id=entry.workspace_id,
        name=entry.name,
        version=entry.version,
        is_global=entry.is_global,
    )
    return _mutation(entry, snapshot=snapshot, reveal_token=True)


@router.post("/reload", response_model=SkillCatalogReloadOut)
async def reload_skill_catalog(request: Request) -> SkillCatalogReloadOut:
    await skill_catalog_store.reload()
    await _audit(request, "skill_catalog_reloaded", 0)
    return SkillCatalogReloadOut(revision=skill_catalog_store.revision)


@router.get("/{entry_id}", response_model=SkillCatalogEntryOut)
async def get_skill_catalog(
    entry_id: int,
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SkillCatalogEntryOut:
    entry = skill_catalog_store.get_by_id(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="skill catalog not found")
    return await skill_catalog_entry_out(entry, public_base_url=get_public_base_url(snapshot))


@router.put("/{entry_id}", response_model=SkillCatalogMutationOut)
async def update_skill_catalog(
    entry_id: int,
    body: SkillCatalogEntryIn,
    request: Request,
    expected_revision: int,
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SkillCatalogMutationOut:
    try:
        entry = await skill_catalog_store.update(
            entry_id,
            body.model_dump(),
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except SkillCatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except SkillCatalogNotFoundError as exc:
        logger.warning("skill catalog update rejected", exc_info=True)
        raise HTTPException(status_code=404, detail="skill catalog not found") from exc
    except SkillCatalogManagedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (SkillCatalogError, ValueError) as exc:
        logger.warning("skill catalog update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid skill catalog entry") from exc
    await _audit(
        request,
        "skill_catalog_updated",
        entry.id,
        workspace_id=entry.workspace_id,
        name=entry.name,
        version=entry.version,
        is_global=entry.is_global,
    )
    return _mutation(entry, snapshot=snapshot)


@router.delete("/{entry_id}", status_code=204)
async def delete_skill_catalog(
    entry_id: int,
    request: Request,
    expected_revision: int,
) -> None:
    target = skill_catalog_store.get_by_id(entry_id)
    try:
        await skill_catalog_store.delete(
            entry_id,
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except SkillCatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except SkillCatalogNotFoundError as exc:
        logger.warning("skill catalog delete rejected", exc_info=True)
        raise HTTPException(status_code=404, detail="skill catalog not found") from exc
    except SkillCatalogManagedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SkillCatalogError as exc:
        logger.warning("skill catalog delete rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid skill catalog entry") from exc
    await _audit(
        request,
        "skill_catalog_deleted",
        entry_id,
        workspace_id=target.workspace_id if target else None,
    )


@router.post("/{entry_id}/rotate-token", response_model=SkillCatalogMutationOut)
async def rotate_skill_catalog_token(
    entry_id: int,
    request: Request,
    expected_revision: int,
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> SkillCatalogMutationOut:
    try:
        entry = await skill_catalog_store.rotate_token(
            entry_id,
            actor=_actor(request),
            expected_revision=expected_revision,
        )
    except SkillCatalogRevisionConflict as exc:
        raise _conflict(exc) from exc
    except SkillCatalogNotFoundError as exc:
        logger.warning("skill catalog token rotation rejected", exc_info=True)
        raise HTTPException(status_code=404, detail="skill catalog not found") from exc
    except SkillCatalogError as exc:
        logger.warning("skill catalog token rotation rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid skill catalog entry") from exc
    await _audit(
        request,
        "skill_catalog_token_rotated",
        entry.id,
        workspace_id=entry.workspace_id,
        name=entry.name,
    )
    return _mutation(entry, snapshot=snapshot, reveal_token=True)
