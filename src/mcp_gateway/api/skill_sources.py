"""Admin API for git-backed skill sources.

All routes are admin-only, like the hosted skill catalog itself. Credentials
are write-only: responses expose only a masked hint, and audit rows carry the
source id, label, host and ref - never the URL's credentials (the URL cannot
contain any) or the token.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.api.deps import get_config_store
from mcp_gateway.api.schemas.skill_sources import (
    SkillSourceCredentialIn,
    SkillSourceIn,
    SkillSourceListOut,
    SkillSourceOut,
    SkillSourceRevisionsOut,
    SkillSourceSyncOut,
    SkillSourceUpdate,
    revision_out,
    source_out,
)
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.dependencies import require_admin
from mcp_gateway.config import settings
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db.session import get_session
from mcp_gateway.skills.catalog_store import SkillCatalogRevisionConflict
from mcp_gateway.skills.git_source import (
    SkillSourceError,
    validate_ref,
    validate_repo_url,
    validate_subdir,
)
from mcp_gateway.skills.source_store import (
    SkillSourceConflictError,
    SkillSourceNotFoundError,
    create_source,
    delete_source,
    get_source,
    list_revisions,
    list_sources,
    update_source,
)
from mcp_gateway.skills.source_sync import SyncOutcome, apply_revision, sync_source

router = APIRouter(
    prefix="/api/admin/skills/sources",
    tags=["admin-skill-sources"],
    dependencies=[Depends(require_admin)],
)

logger = logging.getLogger(__name__)


def _actor(request: Request) -> str:
    return str(getattr(request.state, "admin_user_id", "admin"))


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _conflict() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail="the skill catalog changed concurrently; reload and retry",
    )


def _validated_create(payload: SkillSourceIn) -> dict[str, object]:
    data = payload.model_dump()
    data["repo_url"] = validate_repo_url(payload.repo_url, settings.skills_sync_allowed_hosts)
    data["ref"] = validate_ref(payload.ref)
    data["subdir"] = validate_subdir(payload.subdir)
    interval = payload.schedule_seconds or settings.skills_sync_default_interval
    data["schedule_seconds"] = max(settings.skills_sync_min_interval, interval)
    if payload.auto_apply is None:
        data["auto_apply"] = settings.skills_sync_auto_apply_default
    return data


def _validated_update(payload: SkillSourceUpdate) -> dict[str, object]:
    data = payload.model_dump(exclude_unset=True)
    if data.get("repo_url") is not None:
        data["repo_url"] = validate_repo_url(
            str(data["repo_url"]), settings.skills_sync_allowed_hosts
        )
    if data.get("ref") is not None:
        data["ref"] = validate_ref(str(data["ref"]))
    if data.get("subdir") is not None:
        data["subdir"] = validate_subdir(str(data["subdir"]))
    if data.get("schedule_seconds") is not None:
        data["schedule_seconds"] = max(
            settings.skills_sync_min_interval, int(data["schedule_seconds"])
        )
    return data


async def _source_or_404(db: AsyncSession, source_id: int):
    row = await get_source(db, source_id)
    if row is None:
        raise HTTPException(status_code=404, detail="skill source not found")
    return row


def _sync_out(outcome: SyncOutcome) -> SkillSourceSyncOut:
    return SkillSourceSyncOut(
        source_id=outcome.source_id,
        status=outcome.status,
        commit=outcome.commit,
        revision_id=outcome.revision_id,
        catalog_revision=outcome.catalog_revision,
        diff=outcome.diff,
        error_category=outcome.error_category,
        error=outcome.error,
    )


@router.get("", response_model=SkillSourceListOut)
async def list_skill_sources(db: AsyncSession = Depends(get_session)) -> SkillSourceListOut:
    return SkillSourceListOut(sources=[source_out(row) for row in await list_sources(db)])


@router.post("", response_model=SkillSourceOut, status_code=201)
async def create_skill_source(
    body: SkillSourceIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> SkillSourceOut:
    try:
        data = _validated_create(body)
        async with db.begin():
            row = await create_source(db, data, actor=_actor(request), master_key=store.master_key)
            await record_audit(
                operation="skill_source_created",
                workspace_id=row.workspace_id,
                details=details(
                    skill_source_id=row.id,
                    source_label=row.label,
                    host=_host(row.repo_url),
                    ref=row.ref,
                    subdir=row.subdir,
                    is_global=row.is_global,
                ),
            )
            return source_out(row)
    except SkillSourceConflictError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillSourceError as exc:
        raise HTTPException(status_code=400, detail=f"{exc.category}: {exc.message}") from exc
    except ValueError as exc:
        logger.warning("skill source create rejected", exc_info=True)
        raise HTTPException(status_code=400, detail="invalid skill source") from exc


@router.get("/{source_id}", response_model=SkillSourceOut)
async def get_skill_source(
    source_id: int, db: AsyncSession = Depends(get_session)
) -> SkillSourceOut:
    return source_out(await _source_or_404(db, source_id))


@router.put("/{source_id}", response_model=SkillSourceOut)
async def update_skill_source(
    source_id: int,
    body: SkillSourceUpdate,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> SkillSourceOut:
    try:
        data = _validated_update(body)
        async with db.begin():
            row = await _source_or_404(db, source_id)
            await update_source(db, row, data, actor=_actor(request), master_key=store.master_key)
            await record_audit(
                operation="skill_source_updated",
                workspace_id=row.workspace_id,
                details=details(
                    skill_source_id=row.id,
                    source_label=row.label,
                    host=_host(row.repo_url),
                    ref=row.ref,
                    subdir=row.subdir,
                    is_global=row.is_global,
                ),
            )
            return source_out(row)
    except SkillSourceConflictError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillSourceError as exc:
        raise HTTPException(status_code=400, detail=f"{exc.category}: {exc.message}") from exc
    except ValueError as exc:
        logger.warning("skill source update rejected", exc_info=True)
        raise HTTPException(status_code=400, detail=str(exc)[:200]) from exc


@router.delete("/{source_id}", status_code=204)
async def delete_skill_source(
    source_id: int,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> None:
    async with db.begin():
        row = await _source_or_404(db, source_id)
        await record_audit(
            operation="skill_source_deleted",
            workspace_id=row.workspace_id,
            details=details(
                skill_source_id=row.id,
                source_label=row.label,
                host=_host(row.repo_url),
                is_global=row.is_global,
            ),
        )
        await delete_source(db, row)


@router.post("/{source_id}/sync", response_model=SkillSourceSyncOut)
async def sync_skill_source(
    source_id: int,
    request: Request,
    apply: bool | None = None,
    expected_revision: int | None = None,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> SkillSourceSyncOut:
    await _source_or_404(db, source_id)
    try:
        outcome = await sync_source(
            source_id,
            apply=apply,
            actor=_actor(request),
            expected_revision=expected_revision,
            master_key=store.master_key,
        )
    except SkillSourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail="skill source not found") from exc
    except SkillCatalogRevisionConflict as exc:
        raise _conflict() from exc
    if outcome.status == "locked":
        raise HTTPException(status_code=409, detail="a sync is already running for this source")
    if outcome.error_category == "conflict":
        raise HTTPException(status_code=409, detail="a skill name conflicts with the catalog")
    return _sync_out(outcome)


@router.get("/{source_id}/revisions", response_model=SkillSourceRevisionsOut)
async def list_skill_source_revisions(
    source_id: int, db: AsyncSession = Depends(get_session)
) -> SkillSourceRevisionsOut:
    await _source_or_404(db, source_id)
    rows = await list_revisions(db, source_id)
    return SkillSourceRevisionsOut(revisions=[revision_out(row) for row in rows])


@router.post("/{source_id}/revisions/{revision_id}/apply", response_model=SkillSourceSyncOut)
async def apply_skill_source_revision(
    source_id: int,
    revision_id: int,
    request: Request,
    expected_revision: int | None = None,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> SkillSourceSyncOut:
    await _source_or_404(db, source_id)
    try:
        outcome = await apply_revision(
            source_id,
            revision_id,
            actor=_actor(request),
            expected_revision=expected_revision,
            master_key=store.master_key,
        )
    except SkillSourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail="skill source revision not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:200]) from exc
    except SkillSourceError as exc:
        raise HTTPException(status_code=400, detail=f"{exc.category}: {exc.message}") from exc
    except SkillCatalogRevisionConflict as exc:
        raise _conflict() from exc
    return _sync_out(outcome)


@router.post("/{source_id}/rollback", response_model=SkillSourceSyncOut)
async def rollback_skill_source(
    source_id: int,
    revision_id: int,
    request: Request,
    expected_revision: int | None = None,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> SkillSourceSyncOut:
    row = await _source_or_404(db, source_id)
    previous_commit = row.last_commit
    try:
        outcome = await apply_revision(
            source_id,
            revision_id,
            actor=_actor(request),
            expected_revision=expected_revision,
            master_key=store.master_key,
            allowed_states=("applied",),
        )
    except SkillSourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail="skill source revision not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:200]) from exc
    except SkillSourceError as exc:
        raise HTTPException(status_code=400, detail=f"{exc.category}: {exc.message}") from exc
    except SkillCatalogRevisionConflict as exc:
        raise _conflict() from exc
    await record_audit(
        operation="skill_source_rolled_back",
        workspace_id=row.workspace_id,
        details=details(
            skill_source_id=row.id,
            source_label=row.label,
            revision_id=revision_id,
            previous_commit=previous_commit,
            commit=outcome.commit,
            status=outcome.status,
        ),
    )
    return _sync_out(outcome)


@router.post("/{source_id}/rotate-credential", response_model=SkillSourceOut)
async def rotate_skill_source_credential(
    source_id: int,
    body: SkillSourceCredentialIn,
    request: Request,
    db: AsyncSession = Depends(get_session),
    store: ConfigStore = Depends(get_config_store),
) -> SkillSourceOut:
    async with db.begin():
        row = await _source_or_404(db, source_id)
        await update_source(
            db,
            row,
            {"credential": body.credential},
            actor=_actor(request),
            master_key=store.master_key,
        )
        await record_audit(
            operation="skill_source_credential_rotated",
            workspace_id=row.workspace_id,
            details=details(
                skill_source_id=row.id,
                source_label=row.label,
                hint_suffix=(row.credential_hint or "")[-4:],
            ),
        )
        return source_out(row)
