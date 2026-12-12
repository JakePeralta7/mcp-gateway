"""Postgres-backed store for the MCP catalog.

The shipped YAML files seed a fresh database once. After that, ``mcp_catalog_entries``
is the source of truth and the in-memory ``CATALOG`` dict is only a read-through
snapshot for the synchronous manager/gatekeeper call sites. Writes use a global
revision for optimistic concurrency and emit a Postgres NOTIFY so other replicas
reload their snapshot.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.db.models import CatalogState, Mcp
from mcp_gateway.db.models import McpCatalogEntry as CatalogEntryRow
from mcp_gateway.db.revisioned import (
    CATALOG_RESOURCE,
    STATE_ID,
    bump_revision,
    lock_revision,
)
from mcp_gateway.mcps.catalog import (
    CatalogEntryModel,
    EnvVarSpec,
    McpCatalogEntry,
    entry_payload,
    load_catalog,
    replace_catalog,
)

logger = logging.getLogger(__name__)

_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,99}$")


class CatalogError(RuntimeError):
    """Raised for invalid catalog writes."""


class CatalogRevisionConflict(CatalogError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"catalog revision conflict: expected {expected}, current {actual}")
        self.expected = expected
        self.actual = actual


def _missing_catalog() -> Exception:
    return CatalogError("catalog has not been initialised")


def _catalog_conflict(expected: int, actual: int) -> Exception:
    return CatalogRevisionConflict(expected, actual)


class CatalogKeyError(CatalogError):
    """Duplicate, immutable, or referenced key."""


class CatalogNotFoundError(CatalogKeyError):
    pass


class CatalogDuplicateError(CatalogKeyError):
    pass


class CatalogInUseError(CatalogKeyError):
    def __init__(self, blockers: list[str]) -> None:
        names = ", ".join(blockers)
        super().__init__(
            f"catalog entry is used by MCP(s): {names} and cannot be deleted"
        )
        self.blockers = blockers


def validate_key(key: str) -> str:
    """Keys are used in tool/UI identifiers, so keep them DNS-label-like."""
    if not _KEY_PATTERN.fullmatch(key):
        raise CatalogError(
            "key must be 2-100 lowercase letters, digits, hyphens or underscores, "
            "starting with a letter or digit"
        )
    return key


def entry_from_model(model: CatalogEntryModel, **metadata: Any) -> McpCatalogEntry:
    """Convert a validated API/YAML model into the runtime dataclass."""
    return McpCatalogEntry(
        key=model.key,
        name=model.name,
        description=model.description,
        image=model.image,
        command=tuple(model.command),
        env=tuple(_env_spec(v) for v in model.env),
        persistent=model.persistent,
        data_path=model.data_path,
        tool_annotations=dict(model.tool_annotations),
        transport=model.transport,
        container_port=model.container_port,
        path=model.path,
        publish=model.publish,
        network=model.network,
        disable_network=model.disable_network,
        headers=dict(model.headers),
        **metadata,
    )


def _env_spec(v: Any) -> EnvVarSpec:
    return EnvVarSpec(
        name=v.name,
        description=v.description,
        required=v.required,
        default=v.default,
        secret=v.secret,
    )


def entry_from_row(row: CatalogEntryRow) -> McpCatalogEntry:
    """Rebuild a runtime entry from a database row."""
    model = CatalogEntryModel.model_validate(
        {
            "key": row.key,
            "name": row.name,
            "description": row.description,
            "image": row.image,
            "command": row.command or [],
            "env": row.env or [],
            "persistent": row.persistent,
            "data_path": row.data_path,
            "tool_annotations": row.tool_annotations or {},
            "transport": row.transport,
            "container_port": row.container_port,
            "path": row.path,
            "publish": row.publish,
            "network": row.network,
            "disable_network": row.disable_network,
            "headers": row.headers or {},
        }
    )
    return entry_from_model(
        model,
        source=row.source,
        seed_hash=row.seed_hash,
        revision=row.revision,
        updated_at=row.updated_at.isoformat() if row.updated_at else None,
        updated_by=row.updated_by,
    )


def _row_values(
    entry: McpCatalogEntry, *, revision: int, source: str, actor: str
) -> dict[str, Any]:
    payload = entry_payload(entry)
    return {
        "key": payload["key"],
        "name": payload["name"],
        "description": payload["description"],
        "image": payload["image"],
        "command": payload["command"],
        "env": payload["env"],
        "persistent": payload["persistent"],
        "data_path": payload["data_path"],
        "tool_annotations": payload["tool_annotations"],
        "transport": payload["transport"],
        "container_port": payload["container_port"],
        "path": payload["path"],
        "publish": payload["publish"],
        "network": payload["network"],
        "disable_network": payload["disable_network"],
        "headers": payload["headers"],
        "source": source,
        "seed_hash": entry.seed_hash,
        "revision": revision,
        "updated_by": actor,
        "deleted": False,
    }


class CatalogStore:
    def __init__(self) -> None:
        self._factory: async_sessionmaker[AsyncSession] | None = None
        self._revision = 0
        self._loaded = False
        # Serialises concurrent reloads so a slow reader cannot overwrite a
        # newer snapshot applied by another NOTIFY/writer. The lock is bound to
        # its event loop; tests (and asyncio.run preloads) use several loops.
        self._reload_lock: asyncio.Lock | None = None
        self._reload_lock_loop: asyncio.AbstractEventLoop | None = None

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def loaded(self) -> bool:
        return self._loaded

    def _lock_for_current_loop(self) -> asyncio.Lock:
        """Return a reload lock bound to the currently running event loop."""
        loop = asyncio.get_running_loop()
        if self._reload_lock_loop is not loop:
            self._reload_lock_loop = loop
            self._reload_lock = asyncio.Lock()
        lock = self._reload_lock
        if lock is None:
            raise RuntimeError("reload lock is not initialized")
        return lock

    async def start(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory
        await self._seed_if_empty(factory)
        await self.reload(factory)

    async def reload(self, factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("CatalogStore has no session factory")
        async with self._lock_for_current_loop():
            entries: dict[str, McpCatalogEntry] = {}
            # A revision is only meaningful when it describes the rows we just
            # read. Re-read it after the rows so a concurrent commit cannot
            # tag an older snapshot with the new revision; NOTIFY handlers can
            # then rely on ``revision`` to decide whether to skip a reload.
            for _attempt in range(3):
                entries = {}
                async with factory() as db:
                    revision_before = (
                        await db.execute(
                            select(CatalogState.revision).where(CatalogState.id == STATE_ID)
                        )
                    ).scalar_one_or_none() or 0
                    rows = (
                        await db.execute(
                            select(CatalogEntryRow).where(CatalogEntryRow.deleted.is_(False))
                        )
                    ).scalars().all()
                    for row in rows:
                        try:
                            entries[row.key] = entry_from_row(row)
                        except Exception:  # noqa: BLE001 - one bad row must not stop startup
                            logger.warning(
                                "Ignoring invalid catalog row %s", row.key, exc_info=True
                            )
                    revision_after = (
                        await db.execute(
                            select(CatalogState.revision).where(CatalogState.id == STATE_ID)
                        )
                    ).scalar_one_or_none() or 0

                if revision_before == revision_after:
                    break
                logger.debug(
                    "MCP catalog changed during reload (%d -> %d); retrying",
                    revision_before,
                    revision_after,
                )
            else:
                raise CatalogError("catalog changed repeatedly while reloading")
            revision = revision_after

            replace_catalog(entries)
            self._revision = revision
            self._loaded = True

    async def _seed_if_empty(self, factory: async_sessionmaker[AsyncSession]) -> None:
        """Insert shipped presets that have never existed in this database."""
        shipped = load_catalog()
        async with factory() as db:
            state = await db.get(CatalogState, STATE_ID)
            if state is None:
                db.add(CatalogState(id=STATE_ID, revision=1))
            existing = set((await db.execute(select(CatalogEntryRow.key))).scalars().all())
            added = 0
            for key, entry in shipped.items():
                if key in existing:
                    continue
                db.add(
                    CatalogEntryRow(
                        **_row_values(
                            entry, revision=1, source="builtin", actor="bootstrap"
                        )
                    )
                )
                added += 1
            if added == 0 and state is not None:
                return
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                return
            logger.info("Seeded %d MCP catalog entry(ies)", added)

    async def create(
        self,
        payload: dict[str, Any],
        *,
        actor: str,
        expected_revision: int,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> McpCatalogEntry:
        entry = validate_and_build(payload)
        entry = replace(entry, source="custom", seed_hash=None)
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_catalog,
                    conflict_error=_catalog_conflict,
                )
                row = await _row_by_key(db, entry.key)
                if row is not None and not row.deleted:
                    raise CatalogDuplicateError(f"catalog entry {entry.key!r} already exists")
                values = _row_values(
                    entry, revision=current + 1, source="custom", actor=actor
                )
                if row is None:
                    db.add(CatalogEntryRow(**values))
                else:
                    # Reuse a tombstone instead of deleting it: a shipped preset
                    # must stay deleted across restarts.
                    for key, value in values.items():
                        setattr(row, key, value)
                await bump_revision(db, CATALOG_RESOURCE, current)
        await self.reload(factory)
        return entry

    async def update(
        self,
        key: str,
        payload: dict[str, Any],
        *,
        actor: str,
        expected_revision: int,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> McpCatalogEntry:
        payload = dict(payload)
        if "key" in payload and payload["key"] != key:
            raise CatalogKeyError("catalog entry key is immutable")
        payload["key"] = key
        entry = validate_and_build(payload)
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_catalog,
                    conflict_error=_catalog_conflict,
                )
                row = await _row_by_key(db, key)
                if row is None or row.deleted:
                    raise CatalogNotFoundError(f"catalog entry {key!r} not found")
                values = _row_values(
                    entry,
                    revision=current + 1,
                    source=row.source,
                    actor=actor,
                )
                # Keep the fingerprint of the shipped default so drift can be
                # reported even after a built-in entry has been edited.
                values["seed_hash"] = row.seed_hash
                for field_name, value in values.items():
                    setattr(row, field_name, value)
                await bump_revision(db, CATALOG_RESOURCE, current)
        await self.reload(factory)
        return entry

    async def delete(
        self,
        key: str,
        *,
        actor: str,
        expected_revision: int,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_catalog,
                    conflict_error=_catalog_conflict,
                )
                row = await _row_by_key(db, key)
                if row is None or row.deleted:
                    raise CatalogNotFoundError(f"catalog entry {key!r} not found")
                blockers = (
                    await db.execute(
                        select(Mcp.name)
                        .where(Mcp.catalog_key == key)
                        .order_by(Mcp.name)
                        .limit(20)
                    )
                ).scalars().all()
                if blockers:
                    raise CatalogInUseError(list(blockers))
                row.deleted = True
                row.revision = current + 1
                row.updated_by = actor
                await bump_revision(db, CATALOG_RESOURCE, current)
        await self.reload(factory)


def validate_and_build(payload: dict[str, Any]) -> McpCatalogEntry:
    """Validate API input with exactly the same rules as shipped YAML."""
    if not isinstance(payload, dict):
        raise CatalogError("catalog entry must be an object")
    key = payload.get("key")
    if not isinstance(key, str):
        raise CatalogError("key is required")
    validate_key(key)
    try:
        model = CatalogEntryModel.model_validate(payload)
    except Exception as exc:  # pydantic ValidationError and friends
        raise CatalogError(str(exc)) from exc
    names = [v.name for v in model.env]
    if len(set(names)) != len(names):
        raise CatalogError("env variable names must be unique")
    if any(not name.strip() for name in names):
        raise CatalogError("env variable names must not be blank")
    return entry_from_model(model)


async def _row_by_key(db: AsyncSession, key: str) -> CatalogEntryRow | None:
    return (
        await db.execute(select(CatalogEntryRow).where(CatalogEntryRow.key == key))
    ).scalar_one_or_none()


async def reload_on_catalog_notification(store: CatalogStore, revision: int) -> None:
    """Reload the catalog snapshot when a NOTIFY arrives with a newer revision."""
    if revision <= store.revision:
        return
    await asyncio.sleep(0)  # yield to the event loop before touching the DB
    for _attempt in range(3):
        try:
            await store.reload()
        except CatalogError:
            logger.exception("Ignoring invalid catalog notification at revision %d", revision)
            return
        # A reload that started before this notification committed may finish
        # with an older snapshot. Never treat that as proof we saw ``revision``.
        if store.revision >= revision:
            logger.info("Reloaded MCP catalog at revision %d", store.revision)
            return
    logger.warning(
        "Catalog notification at revision %d not visible after %d reloads (now %d)",
        revision,
        3,
        store.revision,
    )


catalog_store = CatalogStore()
