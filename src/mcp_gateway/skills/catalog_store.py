"""Postgres-backed store for hosted HTTP skill catalogs.

The database is the source of truth. A singleton revision provides optimistic
concurrency across admins and replicas; every mutation emits a Postgres NOTIFY
so other replicas reload their in-memory catalog snapshot.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.db.models import SkillCatalogEntry as SkillCatalogEntryRow
from mcp_gateway.db.models import SkillCatalogFile as SkillCatalogFileRow
from mcp_gateway.db.models import SkillCatalogState, Workspace
from mcp_gateway.db.revisioned import (
    SKILL_CATALOG_RESOURCE,
    STATE_ID,
    bump_revision,
    lock_revision,
)
from mcp_gateway.skills.catalog import (
    SKILL_FILE,
    SkillCatalogError,
    SkillFile,
    ValidatedSkill,
    validate_and_build,
)

logger = logging.getLogger(__name__)

class SkillCatalogRevisionConflict(RuntimeError):
    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"skill catalog revision conflict: expected {expected}, current {actual}"
        )
        self.expected = expected
        self.actual = actual


def _missing_skill_catalog() -> Exception:
    return SkillCatalogError("skill catalog has not been initialised")


def _skill_catalog_conflict(expected: int, actual: int) -> Exception:
    return SkillCatalogRevisionConflict(expected, actual)


class SkillCatalogNotFoundError(RuntimeError):
    pass


@dataclass(frozen=True)
class HostedSkill:
    """Read-only snapshot entry used by the public catalog and admin API."""

    id: int
    workspace_id: int
    is_global: bool
    name: str
    description: str
    manifest: str
    enabled: bool
    catalog_token: str
    version: str
    files: tuple[SkillFile, ...]
    revision: int
    updated_at: str | None
    updated_by: str | None


@dataclass(frozen=True)
class HostedCatalog:
    """A token-protected catalog scope (global or one workspace)."""

    token: str
    workspace_id: int | None
    entry_id: int
    skill_count: int
    enabled_skill_count: int


def entry_from_validated(validated: ValidatedSkill, *, token: str, **metadata: Any) -> HostedSkill:
    return HostedSkill(
        workspace_id=validated.workspace_id,
        is_global=validated.is_global,
        name=validated.name,
        description=validated.description,
        manifest=validated.manifest,
        enabled=validated.enabled,
        catalog_token=token,
        version=validated.version,
        files=validated.files,
        **metadata,
    )


def _visible_skills(
    entries: Iterable[HostedSkill], workspace_id: int | None
) -> list[HostedSkill]:
    """Return skills served by one catalog scope, sorted by name."""
    if workspace_id is None:
        items = [item for item in entries if item.is_global]
    else:
        items = [
            item
            for item in entries
            if item.is_global or item.workspace_id == workspace_id
        ]
    return sorted(items, key=lambda item: item.name)


class SkillCatalogStore:
    def __init__(self) -> None:
        self._factory: async_sessionmaker[AsyncSession] | None = None
        self._revision = 0
        self._loaded = False
        self._by_token: dict[str, HostedCatalog] = {}
        self._by_id: dict[int, HostedSkill] = {}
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

    def get_by_token(self, token: str) -> HostedCatalog | None:
        return self._by_token.get(token)

    def get_by_id(self, entry_id: int) -> HostedSkill | None:
        return self._by_id.get(entry_id)

    def entries(self, *, enabled_only: bool = False) -> list[HostedSkill]:
        items: Iterable[HostedSkill] = self._by_id.values()
        if enabled_only:
            items = [item for item in items if item.enabled]
        return sorted(items, key=lambda item: item.name)

    def catalogs(self) -> list[HostedCatalog]:
        """Return one catalog descriptor per scope, global catalog first."""
        return sorted(
            self._by_token.values(),
            key=lambda item: (item.workspace_id is not None, item.workspace_id or 0),
        )

    def skills_for_catalog(
        self, catalog: HostedCatalog, *, enabled_only: bool = True
    ) -> list[HostedSkill]:
        """Skills visible through a catalog: global skills plus its workspace skills."""
        items = _visible_skills(self._by_id.values(), catalog.workspace_id)
        if enabled_only:
            items = [item for item in items if item.enabled]
        return items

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
        await self._ensure_state(factory)
        await self.reload(factory)

    async def reload(self, factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("SkillCatalogStore has no session factory")

        async with self._lock_for_current_loop():
            by_id: dict[int, HostedSkill] = {}
            # A revision is only meaningful when it describes the rows we just
            # read. Re-read it after the rows so a concurrent commit cannot
            # tag an older snapshot with the new revision; NOTIFY handlers can
            # then rely on ``revision`` to decide whether to skip a reload.
            for _attempt in range(3):
                by_id = {}
                async with factory() as db:
                    revision_before = (
                        await db.execute(
                            select(SkillCatalogState.revision).where(
                                SkillCatalogState.id == STATE_ID
                            )
                        )
                    ).scalar_one_or_none() or 0
                    rows = (
                        await db.execute(
                            select(SkillCatalogEntryRow).where(
                                SkillCatalogEntryRow.deleted.is_(False)
                            )
                        )
                    ).scalars().all()
                    file_rows = (await db.execute(select(SkillCatalogFileRow))).scalars().all()
                    files_by_entry: dict[int, list[dict[str, Any]]] = defaultdict(list)
                    for file_row in file_rows:
                        files_by_entry[file_row.entry_id].append(
                            {"path": file_row.path, "content": file_row.content}
                        )
                    for row in rows:
                        payload = {
                            "workspace_id": row.workspace_id,
                            "is_global": row.is_global,
                            "name": row.name,
                            "description": row.description,
                            "manifest": row.manifest,
                            "enabled": row.enabled,
                            "files": sorted(
                                files_by_entry.get(row.id, []), key=lambda item: item["path"]
                            ),
                        }
                        try:
                            validated = validate_and_build(payload)
                        except Exception:  # noqa: BLE001 - one bad row must not stop startup
                            logger.warning(
                                "Ignoring invalid skill catalog row %s", row.id, exc_info=True
                            )
                            continue
                        entry = entry_from_validated(
                            validated,
                            token=row.catalog_token,
                            id=row.id,
                            revision=row.revision,
                            updated_at=row.updated_at.isoformat() if row.updated_at else None,
                            updated_by=row.updated_by,
                        )
                        by_id[entry.id] = entry
                    revision_after = (
                        await db.execute(
                            select(SkillCatalogState.revision).where(
                                SkillCatalogState.id == STATE_ID
                            )
                        )
                    ).scalar_one_or_none() or 0

                if revision_before == revision_after:
                    break
                logger.debug(
                    "Skill catalog changed during reload (%d -> %d); retrying",
                    revision_before,
                    revision_after,
                )
            else:
                raise SkillCatalogError("skill catalog changed repeatedly while reloading")
            revision = revision_after

            grouped: dict[int | None, list[HostedSkill]] = defaultdict(list)
            for entry in by_id.values():
                scope_id = None if entry.is_global else entry.workspace_id
                grouped[scope_id].append(entry)
            by_token: dict[str, HostedCatalog] = {}
            for workspace_id, items in grouped.items():
                items.sort(key=lambda item: item.id)
                owner = items[0]
                visible = _visible_skills(by_id.values(), workspace_id)
                catalog = HostedCatalog(
                    token=owner.catalog_token,
                    workspace_id=workspace_id,
                    entry_id=owner.id,
                    skill_count=len(visible),
                    enabled_skill_count=sum(1 for item in visible if item.enabled),
                )
                if catalog.token in by_token:
                    logger.warning(
                        "Multiple skill catalog scopes share token suffix %s",
                        catalog.token[-4:],
                    )
                by_token[catalog.token] = catalog

            self._by_token = by_token
            self._by_id = by_id
            self._revision = revision
            self._loaded = True

    async def create(
        self,
        payload: dict[str, Any],
        *,
        actor: str,
        expected_revision: int,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> HostedSkill:
        validated = validate_and_build(payload)
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    SKILL_CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_skill_catalog,
                    conflict_error=_skill_catalog_conflict,
                )
                await _check_workspace(db, validated.workspace_id)
                await _check_name_available(
                    db,
                    validated.name,
                    validated.workspace_id,
                    is_global=validated.is_global,
                )
                token = await _scope_token(
                    db, validated.workspace_id, is_global=validated.is_global
                )
                row = SkillCatalogEntryRow(
                    workspace_id=validated.workspace_id,
                    is_global=validated.is_global,
                    name=validated.name,
                    description=validated.description,
                    manifest=validated.manifest,
                    enabled=validated.enabled,
                    catalog_token=token,
                    version=validated.version,
                    revision=current + 1,
                    updated_by=actor,
                )
                db.add(row)
                await db.flush()
                entry_id = row.id
                for file in validated.contents:
                    if file.path == SKILL_FILE:
                        continue
                    db.add(
                        SkillCatalogFileRow(
                            entry_id=row.id,
                            path=file.path,
                            content=file.content,
                            digest=file.digest,
                            size=file.size,
                        )
                    )
                await bump_revision(db, SKILL_CATALOG_RESOURCE, current)
        await self.reload(factory)
        entry = self.get_by_id(entry_id)
        if entry is None:
            raise RuntimeError("catalog entry is missing after reload")
        return entry

    async def update(
        self,
        entry_id: int,
        payload: dict[str, Any],
        *,
        actor: str,
        expected_revision: int,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> HostedSkill:
        validated = validate_and_build(payload)
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    SKILL_CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_skill_catalog,
                    conflict_error=_skill_catalog_conflict,
                )
                row = await _row_by_id(db, entry_id)
                if row is None or row.deleted:
                    raise SkillCatalogNotFoundError(f"skill catalog {entry_id} not found")
                if (
                    row.workspace_id != validated.workspace_id
                    or row.is_global != validated.is_global
                ):
                    raise SkillCatalogError(
                        "skill owner workspace and Global flag are fixed after creation; "
                        "delete and recreate the skill to move it"
                    )
                await _check_workspace(db, validated.workspace_id)
                await _check_name_available(
                    db,
                    validated.name,
                    validated.workspace_id,
                    is_global=validated.is_global,
                    exclude_id=entry_id,
                )
                row.name = validated.name
                row.description = validated.description
                row.manifest = validated.manifest
                row.enabled = validated.enabled
                row.version = validated.version
                row.revision = current + 1
                row.updated_by = actor
                await db.execute(
                    delete(SkillCatalogFileRow).where(SkillCatalogFileRow.entry_id == row.id)
                )
                for file in validated.contents:
                    if file.path == SKILL_FILE:
                        continue
                    db.add(
                        SkillCatalogFileRow(
                            entry_id=row.id,
                            path=file.path,
                            content=file.content,
                            digest=file.digest,
                            size=file.size,
                        )
                    )
                await bump_revision(db, SKILL_CATALOG_RESOURCE, current)
        await self.reload(factory)
        entry = self.get_by_id(entry_id)
        if entry is None:
            raise RuntimeError("catalog entry is missing after reload")
        return entry

    async def delete(
        self,
        entry_id: int,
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
                    SKILL_CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_skill_catalog,
                    conflict_error=_skill_catalog_conflict,
                )
                row = await _row_by_id(db, entry_id)
                if row is None or row.deleted:
                    raise SkillCatalogNotFoundError(f"skill catalog {entry_id} not found")
                row.deleted = True
                row.revision = current + 1
                row.updated_by = actor
                await bump_revision(db, SKILL_CATALOG_RESOURCE, current)
        await self.reload(factory)

    async def rotate_token(
        self,
        entry_id: int,
        *,
        actor: str,
        expected_revision: int,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> HostedSkill:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    SKILL_CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_skill_catalog,
                    conflict_error=_skill_catalog_conflict,
                )
                row = await _row_by_id(db, entry_id)
                if row is None or row.deleted:
                    raise SkillCatalogNotFoundError(f"skill catalog {entry_id} not found")
                old_token = row.catalog_token
                new_token = await _new_token(db)
                affected = (
                    await db.execute(
                        select(SkillCatalogEntryRow).where(
                            SkillCatalogEntryRow.catalog_token == old_token
                        )
                    )
                ).scalars().all()
                for catalog_row in affected:
                    catalog_row.catalog_token = new_token
                    catalog_row.revision = current + 1
                    catalog_row.updated_by = actor
                await bump_revision(db, SKILL_CATALOG_RESOURCE, current)
        await self.reload(factory)
        entry = self.get_by_id(entry_id)
        if entry is None:
            raise RuntimeError("catalog entry is missing after reload")
        return entry

    async def read_file(self, entry_id: int, path: str) -> str | None:
        factory = self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            row = (
                await db.execute(
                    select(SkillCatalogFileRow).where(
                        SkillCatalogFileRow.entry_id == entry_id,
                        SkillCatalogFileRow.path == path,
                    )
                )
            ).scalar_one_or_none()
            return row.content if row is not None else None

    async def _ensure_state(self, factory: async_sessionmaker[AsyncSession]) -> None:
        async with factory() as db:
            state = await db.get(SkillCatalogState, STATE_ID)
            if state is None:
                db.add(SkillCatalogState(id=STATE_ID, revision=1))
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()


async def _check_workspace(db: AsyncSession, workspace_id: int) -> None:
    if workspace_id <= 0 or await db.get(Workspace, workspace_id) is None:
        raise SkillCatalogError(f"workspace {workspace_id} does not exist")


async def _row_by_id(db: AsyncSession, entry_id: int) -> SkillCatalogEntryRow | None:
    return await db.get(SkillCatalogEntryRow, entry_id)


async def _scope_token(db: AsyncSession, workspace_id: int, *, is_global: bool) -> str:
    """Return the existing catalog token for a scope, or allocate a new one."""
    query = select(SkillCatalogEntryRow.catalog_token).where(
        SkillCatalogEntryRow.deleted.is_(False)
    )
    if is_global:
        query = query.where(SkillCatalogEntryRow.is_global.is_(True))
    else:
        query = query.where(
            SkillCatalogEntryRow.is_global.is_(False),
            SkillCatalogEntryRow.workspace_id == workspace_id,
        )
    existing = (
        await db.execute(query.order_by(SkillCatalogEntryRow.id).limit(1))
    ).scalars().first()
    return existing if existing is not None else await _new_token(db)


async def _check_name_available(
    db: AsyncSession,
    name: str,
    workspace_id: int,
    *,
    is_global: bool,
    exclude_id: int | None = None,
) -> None:
    """Skill names must be unique within every catalog that can serve them."""
    query = select(SkillCatalogEntryRow.id).where(
        SkillCatalogEntryRow.name == name,
        SkillCatalogEntryRow.deleted.is_(False),
    )
    if is_global:
        query = query.where(SkillCatalogEntryRow.is_global.is_(True))
    else:
        query = query.where(
            or_(
                SkillCatalogEntryRow.is_global.is_(True),
                SkillCatalogEntryRow.workspace_id == workspace_id,
            )
        )
    if exclude_id is not None:
        query = query.where(SkillCatalogEntryRow.id != exclude_id)
    duplicate = (await db.execute(query.limit(1))).scalars().first()
    if duplicate is not None:
        scope = "global catalog" if is_global else f"workspace {workspace_id} catalog"
        raise SkillCatalogError(f"skill name {name!r} already exists in the {scope}")


async def _new_token(db: AsyncSession) -> str:
    for _ in range(5):
        token = secrets.token_urlsafe(24)
        existing = (
            await db.execute(
                select(SkillCatalogEntryRow.id).where(
                    SkillCatalogEntryRow.catalog_token == token
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            return token
    raise SkillCatalogError("could not allocate a unique skill catalog token")


async def reload_on_skill_catalog_notification(
    store: SkillCatalogStore, revision: int
) -> None:
    """Reload the skill snapshot when a NOTIFY arrives with a newer revision."""
    if revision <= store.revision:
        return
    await asyncio.sleep(0)  # yield to the event loop before touching the DB
    for _attempt in range(3):
        try:
            await store.reload()
        except SkillCatalogError:
            logger.exception(
                "Ignoring invalid skill catalog notification at revision %d", revision
            )
            return
        # A reload that started before this notification committed may finish
        # with an older snapshot. Never treat that as proof we saw ``revision``.
        if store.revision >= revision:
            logger.info("Reloaded skill catalog at revision %d", store.revision)
            return
    logger.warning(
        "Skill catalog notification at revision %d not visible after %d reloads (now %d)",
        revision,
        3,
        store.revision,
    )


skill_catalog_store = SkillCatalogStore()
