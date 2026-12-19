"""Sync engine for git-backed skill sources.

One run: resolve the ref, shallow-fetch the commit with dulwich, discover and
validate every ``SKILL.md`` bundle, then either stage a review revision or
atomically apply the snapshot through
:meth:`SkillCatalogStore.apply_source_snapshot`. A failure never tombstones
existing entries: the previous catalog keeps serving and the source records a
sanitized error plus a backoff.

Multi-replica safety is one Postgres session advisory lock per source held for
the whole fetch/apply; the catalog revision row lock then serializes the final
write. The scheduler is the existing asyncio-loop pattern, launched from the
app lifespan.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.config import settings
from mcp_gateway.db import session as db_session
from mcp_gateway.db.models import SkillSource
from mcp_gateway.skills.catalog_store import (
    SkillCatalogError,
    SkillCatalogRevisionConflict,
    skill_catalog_store,
)
from mcp_gateway.skills.git_source import (
    FetchedSnapshot,
    SkillSourceError,
    SourceLimits,
    fetch_snapshot,
    resolve_remote_ref,
    validate_ref,
    validate_repo_url,
    validate_subdir,
)
from mcp_gateway.skills.source_store import (
    SkillSourceNotFoundError,
    decrypt_credential,
    get_revision,
    next_sync_at,
    record_revision,
    supersede_pending_revisions,
)

logger = logging.getLogger(__name__)

SYSTEM_ACTOR = "skill-source-scheduler"
SOURCE_LOCK_CLASS = 0x534B4C  # "SKL" (int4)
MAX_BACKOFF_SECONDS = 6 * 60 * 60


def _engine_from_factory(factory: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    """Return the engine a sessionmaker is bound to (never a pooled session)."""
    bind = getattr(factory, "kw", {}).get("bind")
    if bind is None:
        raise RuntimeError("session factory has no bound engine")
    return bind


@asynccontextmanager
async def _source_lock(engine: AsyncEngine, source_id: int) -> AsyncIterator[bool]:
    """Hold one dedicated connection for the whole per-source lock scope.

    Session advisory locks belong to a DBAPI connection, so the unlock must run
    on the exact connection that acquired it. Holding an ``engine.connect()``
    context (the db/migrate.py pattern) pins that connection; committing after
    acquisition ends the transaction without returning it to the pool, so there
    is no idle-in-transaction window and no leak if the body is cancelled.
    """
    async with engine.connect() as connection:
        acquired = bool(
            (
                await connection.execute(
                    text("SELECT pg_try_advisory_lock(:class::int, :id::int)"),
                    {"class": SOURCE_LOCK_CLASS, "id": source_id},
                )
            ).scalar()
        )
        if not acquired:
            yield False
            return
        await connection.commit()  # end the lock txn; the session lock persists
        try:
            yield True
        finally:
            await connection.execute(
                text("SELECT pg_advisory_unlock(:class::int, :id::int)"),
                {"class": SOURCE_LOCK_CLASS, "id": source_id},
            )
            await connection.commit()


def backoff_seconds(interval: int, failure_count: int) -> int:
    """Exponential failure backoff capped at six hours (pure)."""
    exponent = max(0, min(failure_count, 8))
    return int(min(interval * (2**exponent), MAX_BACKOFF_SECONDS))


def sync_delay(interval: int, *, failure_count: int = 0, jitter_fraction: float = 0.0) -> int:
    """Seconds until the next attempt: backoff plus bounded jitter (pure)."""
    base = backoff_seconds(interval, failure_count) if failure_count else interval
    jitter = max(0.0, min(jitter_fraction, 0.25))
    return max(1, int(base * (1 + jitter)))


def plan_snapshot(existing: dict[str, str], incoming: dict[str, str]) -> dict[str, list[str]]:
    """Diff name -> version maps into added/updated/removed lists (pure)."""
    added = sorted(name for name in incoming if name not in existing)
    updated = sorted(
        name for name, version in incoming.items() if name in existing and existing[name] != version
    )
    removed = sorted(name for name in existing if name not in incoming)
    return {"added": added, "updated": updated, "removed": removed}


def _manifest(snapshot: FetchedSnapshot) -> list[dict[str, object]]:
    return [
        {
            "name": item.validated.name,
            "version": item.validated.version,
            "path": item.path,
            "files": [
                {"path": file.path, "digest": file.digest, "size": file.size}
                for file in item.validated.files
            ],
        }
        for item in snapshot.skills
    ]


def _limits() -> SourceLimits:
    return SourceLimits(
        max_repo_bytes=settings.skills_sync_max_repo_bytes,
        max_skills=settings.skills_sync_max_skills,
    )


def _jitter() -> float:
    return random.uniform(0.0, 0.1)


@dataclass(frozen=True)
class SyncOutcome:
    """Result of one sync attempt, safe to return from the API."""

    source_id: int
    status: str  # applied | staged | failed | unchanged | locked
    commit: str | None = None
    revision_id: int | None = None
    catalog_revision: int | None = None
    diff: dict[str, list[str]] | None = None
    error_category: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class _SourceSnapshotRow:
    id: int
    workspace_id: int
    is_global: bool
    label: str
    repo_url: str
    ref: str
    source_mode: str
    subdir: str
    credential_ct: str | None
    schedule_seconds: int
    auto_apply: bool
    last_commit: str | None
    last_good_commit: str | None
    last_status: str
    failure_count: int


def _snapshot_row(row: SkillSource) -> _SourceSnapshotRow:
    return _SourceSnapshotRow(
        id=row.id,
        workspace_id=row.workspace_id,
        is_global=row.is_global,
        label=row.label,
        repo_url=row.repo_url,
        ref=row.ref,
        source_mode=row.source_mode,
        subdir=row.subdir,
        credential_ct=row.credential_ct,
        schedule_seconds=row.schedule_seconds,
        auto_apply=row.auto_apply,
        last_commit=row.last_commit,
        last_good_commit=row.last_good_commit,
        last_status=row.last_status,
        failure_count=row.failure_count,
    )


async def _audit_outcome(
    source: _SourceSnapshotRow,
    operation: str,
    **fields: object,
) -> None:
    # No actor overrides: an API-triggered sync inherits the admin request
    # identity, while the scheduler's default context is the system actor.
    await record_audit(
        operation=operation,
        workspace_id=source.workspace_id,
        details=details(
            skill_source_id=source.id,
            source_label=source.label,
            **fields,
        ),
    )


async def _mark_failure(
    factory: async_sessionmaker[AsyncSession],
    source: _SourceSnapshotRow,
    error: SkillSourceError,
    *,
    commit: str | None,
    actor: str,
) -> None:
    delay = sync_delay(
        source.schedule_seconds,
        failure_count=source.failure_count + 1,
        jitter_fraction=_jitter(),
    )
    async with factory() as db:
        async with db.begin():
            row = await db.get(SkillSource, source.id)
            if row is None:
                return
            row.last_attempt_at = datetime.now(UTC)
            row.last_status = "failed"
            row.last_error = f"{error.category}: {error.message}"
            row.last_commit = commit or row.last_commit
            row.failure_count = row.failure_count + 1
            row.next_sync_at = next_sync_at(delay)
            if commit:
                await record_revision(
                    db,
                    source_id=source.id,
                    commit_sha=commit,
                    state="failed",
                    manifest=[],
                    diff={},
                    error=f"{error.category}: {error.message}",
                    actor=actor,
                    retention=settings.skills_sync_revision_retention,
                )
    logger.warning(
        "skill source sync failed",
        extra={"source_id": source.id, "category": error.category},
    )
    await _audit_outcome(
        source,
        "skill_source_sync_failed",
        error_category=error.category,
        error=error.message,
        commit=commit,
    )


async def _mark_success(
    factory: async_sessionmaker[AsyncSession],
    source: _SourceSnapshotRow,
    snapshot: FetchedSnapshot,
    *,
    applied: bool,
    diff: dict[str, list[str]],
    actor: str,
) -> int:
    delay = sync_delay(source.schedule_seconds, jitter_fraction=_jitter())
    async with factory() as db:
        async with db.begin():
            row = await db.get(SkillSource, source.id)
            if row is None:
                raise SkillSourceNotFoundError(f"skill source {source.id} not found")
            now = datetime.now(UTC)
            row.last_attempt_at = now
            row.last_commit = snapshot.commit
            row.last_status = "applied" if applied else "staged"
            row.last_error = None
            row.failure_count = 0
            row.next_sync_at = next_sync_at(delay)
            if applied:
                row.last_synced_at = now
                row.last_good_commit = snapshot.commit
                await supersede_pending_revisions(db, source.id)
                revision = await record_revision(
                    db,
                    source_id=source.id,
                    commit_sha=snapshot.commit,
                    state="applied",
                    manifest=_manifest(snapshot),
                    diff=diff,
                    actor=actor,
                    retention=settings.skills_sync_revision_retention,
                )
            else:
                revision = await record_revision(
                    db,
                    source_id=source.id,
                    commit_sha=snapshot.commit,
                    state="staged",
                    manifest=_manifest(snapshot),
                    diff=diff,
                    actor=actor,
                    retention=settings.skills_sync_revision_retention,
                )
            return revision.id


async def sync_source(
    source_id: int,
    *,
    apply: bool | None = None,
    actor: str = SYSTEM_ACTOR,
    commit: str | None = None,
    expected_revision: int | None = None,
    factory: async_sessionmaker[AsyncSession] | None = None,
    master_key: bytes,
) -> SyncOutcome:
    """Run one sync for a source, returning a sanitized outcome.

    ``commit`` pins the fetch to a known commit (staged apply / rollback).
    ``apply`` overrides the source's ``auto_apply`` when not None.
    ``master_key`` decrypts the source credential; callers own the store.
    """
    factory = factory or db_session.session_factory
    if factory is None:
        raise RuntimeError("session factory is not configured")

    async with factory() as db:
        row = await db.get(SkillSource, source_id)
        if row is None:
            raise SkillSourceNotFoundError(f"skill source {source_id} not found")
        source = _snapshot_row(row)

    try:
        repo_url = validate_repo_url(source.repo_url, settings.skills_sync_allowed_hosts)
        subdir = validate_subdir(source.subdir)
        ref = validate_ref(commit or source.ref)
        token = decrypt_credential(source.credential_ct, master_key)
    except SkillSourceError as exc:
        await _mark_failure(factory, source, exc, commit=None, actor=actor)
        return SyncOutcome(
            source_id=source_id,
            status="failed",
            error_category=exc.category,
            error=exc.message,
        )
    except Exception:  # noqa: BLE001 - decryption/config errors stay generic
        error = SkillSourceError("auth_failed", "stored credential cannot be decrypted")
        await _mark_failure(factory, source, error, commit=None, actor=actor)
        return SyncOutcome(
            source_id=source_id,
            status="failed",
            error_category=error.category,
            error=error.message,
        )

    async with _source_lock(_engine_from_factory(factory), source_id) as acquired:
        if not acquired:
            return SyncOutcome(source_id=source_id, status="locked")
        resolved: str | None = None
        try:
            resolved = commit or await asyncio.to_thread(
                resolve_remote_ref,
                repo_url,
                ref,
                token=token,
                timeout_seconds=settings.skills_sync_fetch_timeout_seconds,
                max_bytes=settings.skills_sync_max_repo_bytes,
                allowed_hosts=settings.skills_sync_allowed_hosts,
            )
            # Skip when the served snapshot is already this commit
            # (track or pin mode), or when an identical revision is
            # already staged awaiting review - review-first must not
            # append the same revision every interval.
            if commit is None and (
                resolved == source.last_good_commit
                or (resolved == source.last_commit and source.last_status == "staged")
            ):
                delay = sync_delay(source.schedule_seconds, jitter_fraction=_jitter())
                async with factory() as db:
                    async with db.begin():
                        fresh = await db.get(SkillSource, source_id)
                        if fresh is not None:
                            fresh.next_sync_at = next_sync_at(delay)
                return SyncOutcome(
                    source_id=source_id,
                    status="unchanged",
                    commit=resolved,
                    catalog_revision=skill_catalog_store.revision,
                )
            snapshot = await asyncio.to_thread(
                fetch_snapshot,
                repo_url,
                ref,
                subdir=subdir,
                token=token,
                workspace_id=source.workspace_id,
                is_global=source.is_global,
                limits=_limits(),
                commit=commit,
                timeout_seconds=settings.skills_sync_fetch_timeout_seconds,
                allowed_hosts=settings.skills_sync_allowed_hosts,
            )
            incoming = {item.validated.name: item.validated.version for item in snapshot.skills}
            existing = {
                entry.name: entry.version
                for entry in skill_catalog_store.entries()
                if entry.workspace_id == source.workspace_id or source.is_global
            }
            diff = plan_snapshot(existing, incoming)
            should_apply = source.auto_apply if apply is None else apply
            catalog_revision: int | None = None
            if should_apply:
                result = await skill_catalog_store.apply_source_snapshot(
                    source_id=source.id,
                    workspace_id=source.workspace_id,
                    is_global=source.is_global,
                    commit=snapshot.commit,
                    skills=[(item.path, item.validated) for item in snapshot.skills],
                    actor=actor,
                    expected_revision=expected_revision,
                    factory=factory,
                )
                diff = {key: list(value) for key, value in result.diff.items()}
                catalog_revision = result.revision
            # Two transactions by design: the catalog apply above is the
            # authoritative atomic write, then status/revision history is
            # recorded. A crash between them leaves the catalog applied
            # and the source stale; the next run re-applies idempotently
            # (same names/versions) and repairs the history.
            revision_id = await _mark_success(
                factory,
                source,
                snapshot,
                applied=should_apply,
                diff=diff,
                actor=actor,
            )
        except SkillCatalogRevisionConflict:
            raise
        except SkillCatalogError:
            # Name collision with a hand-authored or other-source entry:
            # the snapshot aborted as a whole and the catalog is intact.
            error = SkillSourceError(
                "conflict", "a skill name conflicts with an existing catalog entry"
            )
            await _mark_failure(factory, source, error, commit=commit or resolved, actor=actor)
            return SyncOutcome(
                source_id=source_id,
                status="failed",
                error_category=error.category,
                error=error.message,
            )
        except SkillSourceError as exc:
            await _mark_failure(factory, source, exc, commit=commit or resolved, actor=actor)
            return SyncOutcome(
                source_id=source_id,
                status="failed",
                error_category=exc.category,
                error=exc.message,
            )
        except Exception:  # noqa: BLE001 - unexpected git/store failure
            logger.exception("Unexpected skill source sync failure")
            error = SkillSourceError("fetch_failed", "skill source sync failed")
            await _mark_failure(factory, source, error, commit=commit, actor=actor)
            return SyncOutcome(
                source_id=source_id,
                status="failed",
                error_category=error.category,
                error=error.message,
            )
        await _audit_outcome(
            source,
            "skill_source_synced",
            commit=snapshot.commit,
            applied=should_apply,
            added=len(diff["added"]),
            updated=len(diff["updated"]),
            removed=len(diff["removed"]),
        )
        return SyncOutcome(
            source_id=source_id,
            status="applied" if should_apply else "staged",
            commit=snapshot.commit,
            revision_id=revision_id,
            catalog_revision=catalog_revision,
            diff=diff,
        )


async def apply_revision(
    source_id: int,
    revision_id: int,
    *,
    actor: str,
    expected_revision: int | None = None,
    factory: async_sessionmaker[AsyncSession] | None = None,
    master_key: bytes,
    allowed_states: tuple[str, ...] = ("staged",),
) -> SyncOutcome:
    """Apply one recorded revision by re-fetching its pinned commit.

    Callers choose which revision states are acceptable: the apply route only
    takes a ``staged`` revision, while rollback may target any previously
    ``applied`` one.
    """
    factory = factory or db_session.session_factory
    if factory is None:
        raise RuntimeError("session factory is not configured")
    async with factory() as db:
        target = await get_revision(db, source_id, revision_id)
        if target is None:
            raise SkillSourceNotFoundError(f"skill source revision {revision_id} not found")
        if target.state not in allowed_states:
            raise ValueError(
                f"revision {revision_id} is {target.state!r}; expected one of "
                + ", ".join(allowed_states)
            )
        commit = target.commit_sha
    if not commit:
        raise SkillSourceError("not_found", "revision has no commit to apply")
    return await sync_source(
        source_id,
        apply=True,
        actor=actor,
        commit=commit,
        expected_revision=expected_revision,
        factory=factory,
        master_key=master_key,
    )


async def run_due_sources(
    factory: async_sessionmaker[AsyncSession] | None = None,
    *,
    master_key: bytes,
) -> list[SyncOutcome]:
    """Sync every due source once (scheduler tick body)."""
    factory = factory or db_session.session_factory
    if factory is None:
        return []
    from mcp_gateway.skills.source_store import due_sources

    async with factory() as db:
        ids = [row.id for row in await due_sources(db)]
    outcomes: list[SyncOutcome] = []
    for source_id in ids:
        try:
            outcomes.append(
                await sync_source(
                    source_id, actor=SYSTEM_ACTOR, factory=factory, master_key=master_key
                )
            )
        except SkillCatalogRevisionConflict:
            logger.warning("skill source %s apply lost a catalog revision race", source_id)
        except Exception:  # noqa: BLE001 - one broken source must not stop the tick
            logger.exception("Scheduled skill source sync failed", extra={"source_id": source_id})
    return outcomes


async def skill_source_sync_loop(
    factory: async_sessionmaker[AsyncSession] | None,
    master_key: bytes,
) -> None:
    """Poll due sources forever; errors never kill the loop."""
    while True:
        interval = max(15, int(settings.skills_sync_poll_seconds))
        await asyncio.sleep(interval)
        try:
            await run_due_sources(factory, master_key=master_key)
        except Exception:  # noqa: BLE001 - background loop must survive
            logger.exception("Periodic skill source sync failed")
