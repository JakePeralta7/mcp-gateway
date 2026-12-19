"""Admin API schemas for git-backed skill sources."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from mcp_gateway.db.models import SkillSource, SkillSourceRevision
from mcp_gateway.skills.git_source import sanitize_repo_url


class SkillSourceIn(BaseModel):
    """Create payload. ``credential`` is write-only and never returned."""

    model_config = ConfigDict(extra="forbid")

    workspace_id: int
    is_global: bool = False
    label: str = Field(min_length=1, max_length=100)
    repo_url: str = Field(min_length=1, max_length=2048)
    ref: str = Field(default="main", min_length=1, max_length=200)
    source_mode: Literal["track", "pin"] = "track"
    subdir: str = Field(default="", max_length=500)
    credential: str | None = Field(default=None, max_length=4096, repr=False)
    schedule_seconds: int | None = Field(default=None, ge=60, le=604800)
    auto_apply: bool | None = None
    enabled: bool = True


class SkillSourceUpdate(BaseModel):
    """Editable fields; scope changes are rejected by the store."""

    model_config = ConfigDict(extra="forbid")

    workspace_id: int | None = None
    is_global: bool | None = None
    label: str | None = Field(default=None, min_length=1, max_length=100)
    repo_url: str | None = Field(default=None, min_length=1, max_length=2048)
    ref: str | None = Field(default=None, min_length=1, max_length=200)
    source_mode: Literal["track", "pin"] | None = None
    subdir: str | None = Field(default=None, max_length=500)
    credential: str | None = Field(default=None, max_length=4096, repr=False)
    schedule_seconds: int | None = Field(default=None, ge=60, le=604800)
    auto_apply: bool | None = None
    enabled: bool | None = None


class SkillSourceOut(BaseModel):
    id: int
    workspace_id: int
    is_global: bool
    label: str
    repo_url: str
    ref: str
    source_mode: str
    subdir: str
    credential_hint: str | None = None
    schedule_seconds: int
    auto_apply: bool
    enabled: bool
    next_sync_at: str | None = None
    last_attempt_at: str | None = None
    last_synced_at: str | None = None
    last_commit: str | None = None
    last_good_commit: str | None = None
    last_status: str
    last_error: str | None = None
    failure_count: int
    updated_at: str | None = None
    updated_by: str | None = None


class SkillSourceRevisionOut(BaseModel):
    id: int
    source_id: int
    commit_sha: str | None = None
    state: str
    manifest: list[dict[str, Any]] = Field(default_factory=list)
    diff: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    applied_at: str | None = None
    created_at: str | None = None
    created_by: str | None = None


class SkillSourceListOut(BaseModel):
    sources: list[SkillSourceOut]


class SkillSourceRevisionsOut(BaseModel):
    revisions: list[SkillSourceRevisionOut]


class SkillSourceSyncOut(BaseModel):
    source_id: int
    status: str
    commit: str | None = None
    revision_id: int | None = None
    catalog_revision: int | None = None
    diff: dict[str, list[str]] | None = None
    error_category: str | None = None
    error: str | None = None


class SkillSourceCredentialIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential: str = Field(min_length=1, max_length=4096, repr=False)


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def source_out(row: SkillSource) -> SkillSourceOut:
    return SkillSourceOut(
        id=row.id,
        workspace_id=row.workspace_id,
        is_global=row.is_global,
        label=row.label,
        repo_url=sanitize_repo_url(row.repo_url),
        ref=row.ref,
        source_mode=row.source_mode,
        subdir=row.subdir,
        credential_hint=row.credential_hint,
        schedule_seconds=row.schedule_seconds,
        auto_apply=row.auto_apply,
        enabled=row.enabled,
        next_sync_at=_iso(row.next_sync_at),
        last_attempt_at=_iso(row.last_attempt_at),
        last_synced_at=_iso(row.last_synced_at),
        last_commit=row.last_commit,
        last_good_commit=row.last_good_commit,
        last_status=row.last_status,
        last_error=row.last_error,
        failure_count=row.failure_count,
        updated_at=_iso(row.updated_at),
        updated_by=row.updated_by,
    )


def revision_out(row: SkillSourceRevision) -> SkillSourceRevisionOut:
    return SkillSourceRevisionOut(
        id=row.id,
        source_id=row.source_id,
        commit_sha=row.commit_sha,
        state=row.state,
        manifest=row.manifest or [],
        diff=row.diff or {},
        error=row.error,
        applied_at=_iso(row.applied_at),
        created_at=_iso(row.created_at),
        created_by=row.created_by,
    )
