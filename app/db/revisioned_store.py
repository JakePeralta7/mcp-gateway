"""Shared base for DB-authoritative, revisioned in-memory snapshot stores.

The MCP catalog and skill catalog stores share one lifecycle:

* a process-wide singleton session factory plus a cached, revision-tagged
  in-memory snapshot (``revision``/``loaded``);
* a loop-bound reload lock so a slow reload cannot overwrite a newer snapshot;
* stable-snapshot reloads (the revision is re-read until it brackets the rows);
* row-locked writes that check the caller's expected revision, mutate inside
  the singleton-state transaction, bump the revision (which emits NOTIFY),
  commit, then reload the snapshot.

This module owns that skeleton and its ordering. Domain validation, row
(de)serialisation, snapshot shaping and any multi-revision promotion flow stay
in the owning store, which supplies the hooks below. The lower-level SQL
primitives (``lock_revision``/``bump_revision``/``load_revisioned_snapshot``)
live in :mod:`app.db.revisioned`; this class only composes them.

The base is deliberately generic and imports no catalog domain package, so it
stays inside the ``app.db`` persistence boundary.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import ClassVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.revisioned import (
    LoopBoundLock,
    RevisionedResourceSpec,
    bump_revision,
    load_revisioned_snapshot,
    lock_revision,
)


class RevisionedSnapshotStore[SnapshotT]:
    """Revision/lock/reload/CRUD skeleton shared by the catalog stores.

    Subclasses must set :attr:`resource`, :attr:`reload_label` and
    :attr:`reload_log`, and implement the snapshot/error hooks. They may
    override :meth:`prepare_startup` for one-time state seeding.
    """

    #: Revisioned resource (state table, NOTIFY channel, labels) this store binds.
    resource: ClassVar[RevisionedResourceSpec]
    #: Human label passed to the stable-snapshot reload helper.
    reload_label: ClassVar[str]
    #: Logger used by the stable-snapshot reload helper.
    reload_log: ClassVar[logging.Logger]
    #: RuntimeError message when ``reload()`` has no session factory.
    reload_without_factory_message: ClassVar[str] = "store has no session factory"
    #: RuntimeError message when a write has no session factory.
    write_without_factory_message: ClassVar[str] = "session factory is not configured"

    def __init__(self) -> None:
        self._factory: async_sessionmaker[AsyncSession] | None = None
        self._revision = 0
        self._loaded = False
        # Serialises concurrent reloads so a slow reader cannot overwrite a
        # newer snapshot applied by another NOTIFY/writer. The lock is rebound
        # whenever the running event loop changes (tests, asyncio.run preloads).
        self._reload_lock = LoopBoundLock()

    # -- snapshot state -----------------------------------------------------

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def loaded(self) -> bool:
        return self._loaded

    def _require_factory(
        self,
        factory: async_sessionmaker[AsyncSession] | None,
        message: str,
    ) -> async_sessionmaker[AsyncSession]:
        """Return the explicit factory or the configured one, or fail closed."""
        resolved = factory or self._factory
        if resolved is None:
            raise RuntimeError(message)
        return resolved

    # -- startup ------------------------------------------------------------

    async def start(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Bind the factory, run one-time startup state work, then load."""
        self._factory = factory
        await self.prepare_startup(factory)
        await self.reload(factory)

    async def prepare_startup(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Hook for state-row creation/seed-once work before the first reload.

        The default store has no startup preparation; stores with seed or
        staging flows override this.
        """

    # -- reload template ----------------------------------------------------

    async def reload(self, factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        """Reload the in-memory snapshot at a revision stable across the read."""
        resolved = self._require_factory(factory, self.reload_without_factory_message)
        async with self._reload_lock.for_current_loop():
            # A revision is only meaningful when it describes the rows just
            # read; the shared helper re-reads until before/after match (see
            # ``db.revisioned.load_revisioned_snapshot``).
            snapshot, revision = await load_revisioned_snapshot(
                resolved,
                self.resource,
                self._load_snapshot,
                changed_error=self._changed_reload_error,
                label=self.reload_label,
                log=self.reload_log,
            )
            self._publish_snapshot(snapshot)
            self._revision = revision
            self._loaded = True

    async def _load_snapshot(self, db: AsyncSession) -> SnapshotT:
        """Read all live rows into the store's snapshot shape (hook)."""
        raise NotImplementedError

    def _publish_snapshot(self, snapshot: SnapshotT) -> None:
        """Atomically replace the derived in-memory state from a snapshot (hook)."""
        raise NotImplementedError

    def _changed_reload_error(self) -> Exception:
        """Error raised when the snapshot keeps changing during reload (hook)."""
        raise NotImplementedError

    # -- revision-row locking ----------------------------------------------

    def _missing_state_error(self) -> Exception:
        """Error raised when the singleton state row does not exist (hook)."""
        raise NotImplementedError

    def _conflict_error(self, expected_revision: int, actual_revision: int) -> Exception:
        """Build the store-specific optimistic-concurrency error (hook)."""
        raise NotImplementedError

    async def _lock_state(self, db: AsyncSession, expected_revision: int | None) -> int:
        """Lock the singleton state row and check the expected revision.

        A ``None`` expectation skips the conflict check (startup/promotion
        paths that lock unconditionally); callers passing a concrete revision
        get the store's conflict error on mismatch.
        """
        conflict_error = self._conflict_error if expected_revision is not None else None
        return await lock_revision(
            db,
            self.resource,
            expected_revision,
            missing_error=self._missing_state_error,
            conflict_error=conflict_error,
        )

    async def _bump_state(self, db: AsyncSession, current_revision: int) -> int:
        """Advance the singleton revision and emit its NOTIFY payload."""
        return await bump_revision(db, self.resource, current_revision)

    # -- write transaction --------------------------------------------------

    @asynccontextmanager
    async def _write_transaction(
        self,
        expected_revision: int | None,
        factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        reload_after_commit: bool = True,
    ) -> AsyncIterator[tuple[AsyncSession, int]]:
        """Run one revision-guarded mutation with the standard commit/reload tail.

        Opens a session and transaction, locks the singleton state row against
        ``expected_revision``, yields ``(db, current_revision)`` for the
        store-specific mutation, then bumps the revision. On success the
        transaction commits and the snapshot reloads; on a raised error the
        transaction rolls back and no reload runs -- exactly the previous
        per-method ordering. The yielded ``current_revision`` is the pre-bump
        revision, so row-level ``revision`` columns keep using ``current + 1``.
        """
        resolved = self._require_factory(factory, self.write_without_factory_message)
        async with resolved() as db:
            async with db.begin():
                current = await self._lock_state(db, expected_revision)
                yield db, current
                await bump_revision(db, self.resource, current)
        if reload_after_commit:
            await self.reload(resolved)
