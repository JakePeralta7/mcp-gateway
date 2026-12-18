"""Registry and shared primitives for DB-backed revisioned snapshots.

Config, the MCP catalog and the skill catalog all keep an in-memory snapshot of
Postgres state, guarded by a singleton revision row and converged across
replicas with ``NOTIFY`` plus polling. This module owns only those shared facts:

* the singleton id and revision SQL, derived from the ORM state model;
* the NOTIFY channel and listener label for each resource;
* the loop-bound reload lock shared by the stores;
* row-locked read/bump helpers used by each store.

Validation, CRUD and snapshot construction stay in the owning store.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.db.channels import CATALOG_CHANNEL, CONFIG_CHANNEL, SKILL_CATALOG_CHANNEL
from mcp_gateway.db.models import Base, CatalogState, ConfigState, SkillCatalogState

STATE_ID = 1


@dataclass(frozen=True)
class RevisionedResourceSpec:
    """Identity and revision facts for one DB-authoritative snapshot."""

    name: str
    state_model: type[Base]
    channel: str
    label: str
    state_id: int = STATE_ID

    @property
    def revision_sql(self) -> str:
        """Revision query used by the LISTEN fallback poller."""
        return f"SELECT revision FROM {self.state_model.__tablename__} WHERE id = {self.state_id}"


REVISIONED_RESOURCES: dict[str, RevisionedResourceSpec] = {
    spec.name: spec
    for spec in (
        RevisionedResourceSpec("config", ConfigState, CONFIG_CHANNEL, "config"),
        RevisionedResourceSpec("catalog", CatalogState, CATALOG_CHANNEL, "catalog"),
        RevisionedResourceSpec(
            "skill_catalog", SkillCatalogState, SKILL_CATALOG_CHANNEL, "skill-catalog"
        ),
    )
}

CONFIG_RESOURCE = REVISIONED_RESOURCES["config"]
CATALOG_RESOURCE = REVISIONED_RESOURCES["catalog"]
SKILL_CATALOG_RESOURCE = REVISIONED_RESOURCES["skill_catalog"]


class LoopBoundLock:
    """An asyncio.Lock recreated whenever the running event loop changes.

    asyncio locks are bound to the loop that first uses them; tests and
    ``asyncio.run`` preloads use several loops. Same loop -> same lock;
    a new loop -> a fresh lock, never a lock from a closed loop.

    ``mcps/catalog_store.py`` still has its own local copy of this
    bookkeeping; it moves here once the BE-08 branch lands.
    """

    def __init__(self) -> None:
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def for_current_loop(self) -> asyncio.Lock:
        """Return a lock bound to the currently running event loop."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._lock = asyncio.Lock()
        lock = self._lock
        if lock is None:
            raise RuntimeError("loop-bound lock is not initialized")
        return lock


async def lock_revision(
    db: AsyncSession,
    spec: RevisionedResourceSpec,
    expected_revision: int | None,
    *,
    missing_error: Callable[[], Exception],
    conflict_error: Callable[[int, int], Exception] | None = None,
) -> int:
    """Lock the singleton row and optionally check the caller's revision."""
    state_model: Any = spec.state_model
    state = (
        await db.execute(
            select(state_model).where(state_model.id == spec.state_id).with_for_update()
        )
    ).scalar_one_or_none()
    if state is None:
        raise missing_error()
    current = int(state.revision)
    if conflict_error is not None and expected_revision != current:
        if expected_revision is None:
            raise RuntimeError("expected_revision is required when a conflict error is configured")
        raise conflict_error(expected_revision, current)
    return current


async def bump_revision(db: AsyncSession, spec: RevisionedResourceSpec, current: int) -> int:
    """Advance the singleton revision and emit its NOTIFY payload."""
    state: Any = await db.get(spec.state_model, spec.state_id)
    if state is None:
        raise RuntimeError("revision state row is missing")
    state.revision = current + 1
    await db.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": spec.channel, "payload": str(current + 1)},
    )
    return current + 1


class RevisionedStore(Protocol):
    """The slice of a revisioned store the notification helper needs."""

    @property
    def revision(self) -> int: ...

    async def reload(self) -> None: ...


async def _read_revision(db: AsyncSession, spec: RevisionedResourceSpec) -> int:
    state_model: Any = spec.state_model
    revision = (
        await db.execute(select(state_model.revision).where(state_model.id == spec.state_id))
    ).scalar_one_or_none()
    return int(revision or 0)


async def load_revisioned_snapshot[T](
    factory: async_sessionmaker[AsyncSession],
    spec: RevisionedResourceSpec,
    load_rows: Callable[[AsyncSession], Awaitable[T]],
    *,
    changed_error: Callable[[], Exception],
    label: str,
    log: logging.Logger,
    max_attempts: int = 3,
) -> tuple[T, int]:
    """Load a snapshot whose revision is stable across the row read.

    A revision is only meaningful when it describes the rows just read, so
    the singleton revision is read before and after ``load_rows``; if a
    concurrent commit landed in between, the rows are re-read (up to
    ``max_attempts``) instead of tagging an older snapshot with the new
    revision. NOTIFY handlers can then rely on the returned revision to
    decide whether a reload is needed at all.
    """
    for _attempt in range(max_attempts):
        async with factory() as db:
            revision_before = await _read_revision(db, spec)
            result = await load_rows(db)
            revision_after = await _read_revision(db, spec)
        if revision_before == revision_after:
            return result, revision_after
        log.debug(
            "%s changed during reload (%d -> %d); retrying",
            label,
            revision_before,
            revision_after,
        )
    raise changed_error()


async def reload_on_revision_notification(
    store: RevisionedStore,
    revision: int,
    *,
    error_type: type[Exception] | tuple[type[Exception], ...],
    ignoring_label: str,
    reloaded_label: str,
    warning_label: str,
    log: logging.Logger,
    max_attempts: int = 3,
) -> None:
    """Reload a store snapshot until a notified revision is visible.

    Skips revisions the store has already applied. A reload that started
    before the notification committed may finish with an older snapshot,
    so success is only claimed once ``store.revision`` reaches the notified
    revision (up to ``max_attempts`` reloads).
    """
    if revision <= store.revision:
        return
    await asyncio.sleep(0)  # yield to the event loop before touching the DB
    for _attempt in range(max_attempts):
        try:
            await store.reload()
        except error_type:
            log.exception(
                "Ignoring invalid %s notification at revision %d", ignoring_label, revision
            )
            return
        # A reload that started before this notification committed may finish
        # with an older snapshot. Never treat that as proof we saw ``revision``.
        if store.revision >= revision:
            log.info("Reloaded %s at revision %d", reloaded_label, store.revision)
            return
    log.warning(
        "%s notification at revision %d not visible after %d reloads (now %d)",
        warning_label,
        revision,
        max_attempts,
        store.revision,
    )
