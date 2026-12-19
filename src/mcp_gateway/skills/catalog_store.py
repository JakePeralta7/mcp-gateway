"""Postgres-backed store for hosted HTTP skill catalogs.

The database is the source of truth. A singleton revision provides optimistic
concurrency across admins and replicas; every mutation emits a Postgres NOTIFY
so other replicas reload their in-memory catalog snapshot.
"""

from __future__ import annotations

import logging
import secrets
from collections import defaultdict
from collections.abc import Iterable, Sequence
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
    LoopBoundLock,
    bump_revision,
    load_revisioned_snapshot,
    lock_revision,
    reload_on_revision_notification,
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
        super().__init__(f"skill catalog revision conflict: expected {expected}, current {actual}")
        self.expected = expected
        self.actual = actual


def _missing_skill_catalog() -> Exception:
    return SkillCatalogError("skill catalog has not been initialised")


def _skill_catalog_conflict(expected: int, actual: int) -> Exception:
    return SkillCatalogRevisionConflict(expected, actual)


class SkillCatalogManagedError(SkillCatalogError):
    """A git-source-owned entry cannot be edited or deleted by hand."""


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


def _visible_skills(entries: Iterable[HostedSkill], workspace_id: int | None) -> list[HostedSkill]:
    """Return skills served by one catalog scope, sorted by name."""
    if workspace_id is None:
        items = [item for item in entries if item.is_global]
    else:
        items = [item for item in entries if item.is_global or item.workspace_id == workspace_id]
    return sorted(items, key=lambda item: item.name)


@dataclass(frozen=True)
class SourceSnapshotResult:
    """Outcome of one atomic source snapshot apply."""

    revision: int
    diff: dict[str, list[str]]
    entry_ids: tuple[int, ...]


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
        self._reload_lock = LoopBoundLock()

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

    async def start(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory
        await self._ensure_state(factory)
        await self.reload(factory)

    async def reload(self, factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("SkillCatalogStore has no session factory")

        async with self._reload_lock.for_current_loop():

            async def _load_snapshot(db: AsyncSession) -> dict[int, HostedSkill]:
                by_id: dict[int, HostedSkill] = {}
                rows = (
                    (
                        await db.execute(
                            select(SkillCatalogEntryRow).where(
                                SkillCatalogEntryRow.deleted.is_(False)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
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
                return by_id

            # A revision is only meaningful when it describes the rows just
            # read; the shared helper re-reads until before/after match (see
            # ``db.revisioned.load_revisioned_snapshot``).
            by_id, revision = await load_revisioned_snapshot(
                factory,
                SKILL_CATALOG_RESOURCE,
                _load_snapshot,
                changed_error=lambda: SkillCatalogError(
                    "skill catalog changed repeatedly while reloading"
                ),
                label="Skill catalog",
                log=logger,
            )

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
                if row.source_id is not None:
                    raise SkillCatalogManagedError(
                        f"skill {row.name!r} is managed by git source {row.source_id}; "
                        "edit the repository or detach the source"
                    )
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
                if row.source_id is not None:
                    raise SkillCatalogManagedError(
                        f"skill {row.name!r} is managed by git source {row.source_id}; "
                        "edit the repository or detach the source"
                    )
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
                    (
                        await db.execute(
                            select(SkillCatalogEntryRow).where(
                                SkillCatalogEntryRow.catalog_token == old_token
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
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

    async def apply_source_snapshot(
        self,
        *,
        source_id: int,
        workspace_id: int,
        is_global: bool,
        commit: str,
        skills: Sequence[tuple[str, ValidatedSkill]],
        actor: str,
        expected_revision: int | None = None,
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> SourceSnapshotResult:
        """Atomically upsert and tombstone the entries owned by one source.

        One transaction: the shared catalog revision row is locked, incoming
        bundles are upserted (preserving ``enabled`` on existing rows), entries
        the source no longer provides are tombstoned, and the revision is
        bumped with a NOTIFY so every replica reloads. Any validation or name
        conflict aborts the whole snapshot; the previously served catalog is
        untouched.
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        incoming = {validated.name: (path, validated) for path, validated in skills}
        if len(incoming) != len(skills):
            raise SkillCatalogError("source snapshot contains duplicate skill names")
        for _path, validated in incoming.values():
            if validated.workspace_id != workspace_id or validated.is_global != is_global:
                raise SkillCatalogError("source snapshot scope does not match the source")

        async with factory() as db:
            async with db.begin():
                current = await lock_revision(
                    db,
                    SKILL_CATALOG_RESOURCE,
                    expected_revision,
                    missing_error=_missing_skill_catalog,
                    conflict_error=(
                        _skill_catalog_conflict if expected_revision is not None else None
                    ),
                )
                owned_rows = (
                    (
                        await db.execute(
                            select(SkillCatalogEntryRow).where(
                                SkillCatalogEntryRow.source_id == source_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                owned_by_name = {row.name: row for row in owned_rows}
                added: list[str] = []
                updated: list[str] = []
                entry_ids: list[int] = []

                for name, (source_path, validated) in sorted(incoming.items()):
                    row = owned_by_name.get(name)
                    if row is not None and (
                        row.workspace_id != workspace_id or row.is_global != is_global
                    ):
                        raise SkillCatalogError(
                            f"source-owned skill {name!r} changed catalog scope"
                        )
                    await _check_name_available(
                        db,
                        name,
                        workspace_id,
                        is_global=is_global,
                        exclude_id=row.id if row is not None else None,
                    )
                    if row is None:
                        row = SkillCatalogEntryRow(
                            workspace_id=workspace_id,
                            is_global=is_global,
                            name=name,
                            description=validated.description,
                            manifest=validated.manifest,
                            enabled=validated.enabled,
                            catalog_token=await _scope_token(db, workspace_id, is_global=is_global),
                            version=validated.version,
                            source_id=source_id,
                            source_path=source_path,
                            source_commit=commit,
                            revision=current + 1,
                            updated_by=actor,
                        )
                        db.add(row)
                        await db.flush()
                        added.append(name)
                    else:
                        if row.deleted:
                            added.append(name)
                        elif row.version != validated.version:
                            updated.append(name)
                        row.deleted = False
                        row.description = validated.description
                        row.manifest = validated.manifest
                        row.version = validated.version
                        row.source_path = source_path
                        row.source_commit = commit
                        row.revision = current + 1
                        row.updated_by = actor
                    entry_ids.append(row.id)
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

                removed: list[str] = []
                for name, row in owned_by_name.items():
                    if name in incoming or row.deleted:
                        continue
                    row.deleted = True
                    row.revision = current + 1
                    row.updated_by = actor
                    removed.append(name)

                await bump_revision(db, SKILL_CATALOG_RESOURCE, current)
        await self.reload(factory)
        return SourceSnapshotResult(
            revision=self.revision,
            diff={"added": added, "updated": updated, "removed": removed},
            entry_ids=tuple(sorted(entry_ids)),
        )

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
        (await db.execute(query.order_by(SkillCatalogEntryRow.id).limit(1))).scalars().first()
    )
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
                select(SkillCatalogEntryRow.id).where(SkillCatalogEntryRow.catalog_token == token)
            )
        ).scalar_one_or_none()
        if existing is None:
            return token
    raise SkillCatalogError("could not allocate a unique skill catalog token")


async def reload_on_skill_catalog_notification(store: SkillCatalogStore, revision: int) -> None:
    """Reload the skill snapshot when a NOTIFY arrives with a newer revision."""
    await reload_on_revision_notification(
        store,
        revision,
        error_type=SkillCatalogError,
        ignoring_label="skill catalog",
        reloaded_label="skill catalog",
        warning_label="Skill catalog",
        log=logger,
    )


skill_catalog_store = SkillCatalogStore()
