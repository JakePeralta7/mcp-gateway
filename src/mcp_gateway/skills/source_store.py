"""Persistence for git-backed skill sources and their sync revisions.

The registry owns source rows (fetch coordinates, encrypted credential,
schedule and last status) and the immutable revision trail. Fetching and
catalog writes live in :mod:`mcp_gateway.skills.git_source` and
:mod:`mcp_gateway.skills.source_sync`; this module never touches the network.

Credentials are sealed with the same envelope scheme as every other stored
secret and only a masked hint is ever exposed.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway import secrets as secret_crypto
from mcp_gateway.db.models import SkillCatalogEntry, SkillSource, SkillSourceRevision, Workspace

VALID_SOURCE_MODES = frozenset({"track", "pin"})
VALID_REVISION_STATES = frozenset({"staged", "applied", "failed", "superseded"})
_SHA40 = re.compile(r"^[0-9a-f]{40}$")


def validate_source_mode(ref: str, source_mode: str) -> None:
    """``pin`` means an immutable commit, so its ref must be a full SHA."""
    if source_mode == "pin" and not _SHA40.fullmatch(ref):
        raise ValueError("source_mode=pin requires a 40-character commit SHA ref")


class SkillSourceNotFoundError(RuntimeError):
    """The source row does not exist."""


class SkillSourceConflictError(RuntimeError):
    """A source label already exists in the same catalog scope."""


def credential_hint(token: str) -> str:
    """Masked hint safe to store and return (never the value itself)."""
    return secret_crypto.hint_for(token)


def encrypt_credential(token: str, master_key: bytes) -> tuple[str, str]:
    """Return ``(ciphertext, hint)`` for a source credential."""
    return secret_crypto.encrypt(token, master_key), credential_hint(token)


def decrypt_credential(ciphertext: str | None, master_key: bytes) -> str | None:
    """Decrypt a stored credential; ``None`` when the source has none."""
    if not ciphertext:
        return None
    return secret_crypto.decrypt(ciphertext, master_key)


async def get_source(db: AsyncSession, source_id: int) -> SkillSource | None:
    return await db.get(SkillSource, source_id)


async def list_sources(db: AsyncSession) -> list[SkillSource]:
    rows = (await db.execute(select(SkillSource).order_by(SkillSource.id))).scalars().all()
    return list(rows)


async def due_sources(db: AsyncSession, *, now: datetime | None = None) -> list[SkillSource]:
    """Enabled sources whose next sync time has passed."""
    moment = now or datetime.now(UTC)
    rows = (
        (
            await db.execute(
                select(SkillSource)
                .where(
                    SkillSource.enabled.is_(True),
                    (SkillSource.next_sync_at.is_(None)) | (SkillSource.next_sync_at <= moment),
                )
                .order_by(SkillSource.next_sync_at.asc().nullsfirst(), SkillSource.id)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def _check_workspace(db: AsyncSession, workspace_id: int) -> None:
    if workspace_id <= 0 or await db.get(Workspace, workspace_id) is None:
        raise ValueError(f"workspace {workspace_id} does not exist")


async def _check_label(
    db: AsyncSession,
    label: str,
    workspace_id: int,
    *,
    is_global: bool,
    exclude_id: int | None = None,
) -> None:
    query = select(SkillSource.id).where(
        SkillSource.label == label,
        SkillSource.workspace_id == workspace_id,
        SkillSource.is_global.is_(is_global),
    )
    if exclude_id is not None:
        query = query.where(SkillSource.id != exclude_id)
    if (await db.execute(query.limit(1))).scalar_one_or_none() is not None:
        raise SkillSourceConflictError(f"a source labelled {label!r} already exists in this scope")


async def create_source(
    db: AsyncSession,
    payload: dict[str, Any],
    *,
    actor: str,
    master_key: bytes | None,
) -> SkillSource:
    """Insert a source row; ``credential`` is sealed when present."""
    workspace_id = int(payload["workspace_id"])
    is_global = bool(payload.get("is_global", False))
    label = str(payload["label"]).strip()
    await _check_workspace(db, workspace_id)
    await _check_label(db, label, workspace_id, is_global=is_global)
    validate_source_mode(
        str(payload.get("ref") or "main"), str(payload.get("source_mode") or "track")
    )
    credential = payload.get("credential")
    ciphertext: str | None = None
    hint: str | None = None
    if isinstance(credential, str) and credential:
        if master_key is None:
            raise ValueError("master key is not configured")
        ciphertext, hint = encrypt_credential(credential, master_key)
    row = SkillSource(
        workspace_id=workspace_id,
        is_global=is_global,
        label=label,
        repo_url=str(payload["repo_url"]),
        ref=str(payload.get("ref") or "main"),
        source_mode=str(payload.get("source_mode") or "track"),
        subdir=str(payload.get("subdir") or ""),
        credential_ct=ciphertext,
        credential_hint=hint,
        schedule_seconds=int(payload["schedule_seconds"]),
        auto_apply=bool(payload.get("auto_apply", False)),
        enabled=bool(payload.get("enabled", True)),
        next_sync_at=datetime.now(UTC),
        updated_by=actor,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise SkillSourceConflictError("source label already exists in this scope") from exc
    return row


async def update_source(
    db: AsyncSession,
    row: SkillSource,
    payload: dict[str, Any],
    *,
    actor: str,
    master_key: bytes | None,
) -> SkillSource:
    """Apply an admin edit. Scope (workspace/global) is fixed after creation."""
    if "workspace_id" in payload and int(payload["workspace_id"]) != row.workspace_id:
        raise ValueError("source workspace is fixed after creation")
    if "is_global" in payload and bool(payload["is_global"]) != row.is_global:
        raise ValueError("source Global flag is fixed after creation")
    if "label" in payload:
        label = str(payload["label"]).strip()
        if label != row.label:
            await _check_label(
                db,
                label,
                row.workspace_id,
                is_global=row.is_global,
                exclude_id=row.id,
            )
            row.label = label
    resync = False
    for field in ("repo_url", "ref", "source_mode", "subdir"):
        if field in payload and payload[field] is not None:
            resync = resync or str(payload[field]) != getattr(row, field)
            setattr(row, field, str(payload[field]))
    if payload.get("schedule_seconds") is not None:
        row.schedule_seconds = int(payload["schedule_seconds"])
    if payload.get("auto_apply") is not None:
        row.auto_apply = bool(payload["auto_apply"])
    if payload.get("enabled") is not None:
        row.enabled = bool(payload["enabled"])
        if row.enabled:
            row.next_sync_at = datetime.now(UTC)
    if "credential" in payload:
        credential = payload["credential"]
        if credential == "":
            row.credential_ct = None
            row.credential_hint = None
        elif isinstance(credential, str):
            if master_key is None:
                raise ValueError("master key is not configured")
            row.credential_ct, row.credential_hint = encrypt_credential(credential, master_key)
            resync = True
    validate_source_mode(row.ref, row.source_mode)
    if resync:
        row.next_sync_at = datetime.now(UTC)
    row.updated_by = actor
    await db.flush()
    return row


async def delete_source(db: AsyncSession, row: SkillSource) -> None:
    """Delete a source and detach (never delete) the entries it managed."""
    await db.execute(
        update(SkillCatalogEntry)
        .where(SkillCatalogEntry.source_id == row.id)
        .values(source_id=None, source_path=None, source_commit=None)
    )
    await db.delete(row)
    await db.flush()


async def record_revision(
    db: AsyncSession,
    *,
    source_id: int,
    commit_sha: str | None,
    state: str,
    manifest: list[dict[str, Any]],
    diff: dict[str, Any],
    error: str | None = None,
    actor: str | None = None,
    retention: int = 20,
) -> SkillSourceRevision:
    """Insert one revision row and trim the source's oldest history."""
    if state not in VALID_REVISION_STATES:
        raise ValueError(f"unknown revision state {state!r}")
    row = SkillSourceRevision(
        source_id=source_id,
        commit_sha=commit_sha,
        state=state,
        manifest=manifest,
        diff=diff,
        error=error,
        created_by=actor,
        applied_at=datetime.now(UTC) if state == "applied" else None,
    )
    db.add(row)
    await db.flush()
    if retention > 0:
        keep_ids = (
            (
                await db.execute(
                    select(SkillSourceRevision.id)
                    .where(SkillSourceRevision.source_id == source_id)
                    .order_by(SkillSourceRevision.id.desc())
                    .limit(retention)
                )
            )
            .scalars()
            .all()
        )
        if keep_ids:
            await db.execute(
                delete(SkillSourceRevision).where(
                    SkillSourceRevision.source_id == source_id,
                    SkillSourceRevision.id.not_in(keep_ids),
                )
            )
    return row


async def supersede_pending_revisions(db: AsyncSession, source_id: int) -> None:
    """Mark older staged revisions superseded after a newer apply."""
    rows = (
        (
            await db.execute(
                select(SkillSourceRevision).where(
                    SkillSourceRevision.source_id == source_id,
                    SkillSourceRevision.state == "staged",
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.state = "superseded"


async def get_revision(
    db: AsyncSession, source_id: int, revision_id: int
) -> SkillSourceRevision | None:
    return (
        await db.execute(
            select(SkillSourceRevision).where(
                SkillSourceRevision.id == revision_id,
                SkillSourceRevision.source_id == source_id,
            )
        )
    ).scalar_one_or_none()


async def list_revisions(
    db: AsyncSession, source_id: int, *, limit: int = 50
) -> list[SkillSourceRevision]:
    rows = (
        (
            await db.execute(
                select(SkillSourceRevision)
                .where(SkillSourceRevision.source_id == source_id)
                .order_by(SkillSourceRevision.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


def next_sync_at(interval: int, *, now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) + timedelta(seconds=interval)
