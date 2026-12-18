"""Postgres-backed store for the MCP catalog.

The shipped YAML files seed a fresh database once. After that, ``mcp_catalog_entries``
is the source of truth and the in-memory ``CATALOG`` dict is only a read-through
snapshot for the synchronous manager/gatekeeper call sites. Writes use a global
revision for optimistic concurrency and emit a Postgres NOTIFY so other replicas
reload their snapshot.

T25a layering: startup sync resolves the catalog (seed-once semantics in
``catalog_revisions.build_snapshot_payload``) and captures an immutable
revision when its hash differs from the latest. Fresh installs auto-promote;
existing deployments stage without touching live rows until an explicit
promote applies the snapshot and moves the promoted pointer on the
``CatalogState`` singleton. Admin CRUD above remains immediate (an explicit
operator write), as before T25a.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.db.models import CatalogRevision, CatalogState, Mcp, PolicyPermission
from mcp_gateway.db.models import McpCatalogEntry as CatalogEntryRow
from mcp_gateway.db.revisioned import (
    CATALOG_RESOURCE,
    STATE_ID,
    bump_revision,
    load_revisioned_snapshot,
    lock_revision,
    reload_on_revision_notification,
)
from mcp_gateway.mcps.catalog import (
    CatalogEntryModel,
    EnvVarSpec,
    McpCatalogEntry,
    entry_payload,
    load_catalog,
    replace_catalog,
)
from mcp_gateway.mcps.catalog_revisions import (
    SOURCE_STARTUP_SYNC,
    STATE_PROMOTED,
    STATE_REJECTED,
    STATE_STAGED,
    STATE_SUPERSEDED,
    PreflightResult,
    build_snapshot_payload,
    diff_snapshots,
    live_snapshot_payload,
    preflight_snapshot,
    snapshot_hash,
    summarize_hitl_impact,
)
from mcp_gateway.mcps.hitl_recheck import (
    RECHECK_COMPLETE,
    RECHECK_PENDING,
    RECHECK_UNAVAILABLE,
    build_pending_report,
    complete_report,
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


def _catalog_revision_keep() -> int:
    """Effective ``catalog_revision_retention`` window (DP8).

    The knob is hot-reloadable (`restart_required=False`): read the effective
    DB value when the config store is available (the app_factory retention
    sweep pattern), falling back to the startup `Settings` snapshot.
    """
    from mcp_gateway.config import settings

    fallback = int(settings.catalog_revision_retention)
    try:
        from mcp_gateway.config_store import ConfigStore

        store = ConfigStore.instance()
    except RuntimeError:
        return fallback
    value = store.get_effective("catalog_revision_retention", fallback)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return int(value)


def select_catalog_revision_trim_ids(
    rows: Sequence[CatalogRevision],
    *,
    promoted_revision_id: int | None,
    previous_promoted_revision_id: int | None,
    keep_previous: int,
) -> list[int]:
    """Trim candidates for the catalog-revision retention window.

    Keeps the newest ``keep_previous`` eligible revisions and returns the ids
    of the rest (oldest first). Eligible means not pinned: the promoted
    revision, the one-step-rollback (`previous`) revision, the latest
    revision (the startup-sync hash anchor, so an unchanged catalog is not
    re-captured), ``staged`` revisions (operator work product awaiting a
    promotion decision — never silently deleted) and any revision whose
    post-promotion HITL re-check is still in flight (promoted at some point
    and ``pending``) are never returned. The window therefore applies to
    the non-staged eligible pool (``superseded``/``rejected``). ``keep_previous``
    <= 0 disables trimming (keep all).
    """
    if keep_previous <= 0 or not rows:
        return []
    pinned_ids = {max(int(row.id) for row in rows)}
    for pinned_id in (promoted_revision_id, previous_promoted_revision_id):
        if pinned_id is not None:
            pinned_ids.add(int(pinned_id))
    eligible = [
        row
        for row in rows
        if int(row.id) not in pinned_ids
        and row.state != STATE_STAGED
        and not (row.promoted_at is not None and row.hitl_recheck_status == RECHECK_PENDING)
    ]
    eligible.sort(key=lambda row: int(row.id), reverse=True)
    return sorted(int(row.id) for row in eligible[int(keep_previous) :])


async def trim_old_catalog_revisions(db: AsyncSession, *, keep_previous: int) -> int:
    """Delete catalog revisions beyond the retention window (DP8).

    Locks the `catalog_state` singleton row (`FOR UPDATE`, the same lock every
    catalog write takes) so the promoted/previous pointers cannot move
    between the eligibility read and the delete. Does not commit: the
    caller's transaction is the boundary. Returns the number deleted; 0
    when disabled (never queries) or when nothing is beyond the window.
    """
    if keep_previous <= 0:
        return 0
    state = (
        await db.execute(select(CatalogState).where(CatalogState.id == STATE_ID).with_for_update())
    ).scalar_one_or_none()
    if state is None:
        return 0
    rows = (
        (await db.execute(select(CatalogRevision).order_by(CatalogRevision.id.desc())))
        .scalars()
        .all()
    )
    trim_ids = select_catalog_revision_trim_ids(
        rows,
        promoted_revision_id=state.promoted_revision_id,
        previous_promoted_revision_id=state.previous_promoted_revision_id,
        keep_previous=int(keep_previous),
    )
    if not trim_ids:
        return 0
    trimmed_states = {int(row.id): row.state for row in rows if int(row.id) in set(trim_ids)}
    await db.execute(delete(CatalogRevision).where(CatalogRevision.id.in_(trim_ids)))
    logger.info(
        "catalog_revisions_trimmed",
        extra={
            "count": len(trim_ids),
            "keep_previous": int(keep_previous),
            "trimmed_ids": trim_ids,
            "trimmed_states": trimmed_states,
        },
    )
    return len(trim_ids)


class CatalogPreflightError(CatalogError):
    """A revision snapshot failed preflight; live rows are untouched."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("catalog revision preflight failed: " + "; ".join(errors))
        self.errors = errors


class CatalogPromoteConflict(CatalogError):
    """The promoted pointer moved since the caller read it (optimistic guard)."""

    def __init__(self, expected: int | None, actual: int | None) -> None:
        super().__init__(
            f"promoted catalog revision conflict: expected {expected}, current {actual}"
        )
        self.expected = expected
        self.actual = actual


class CatalogRevisionNotFoundError(CatalogError):
    """No catalog revision with the requested id."""


#: Synchronous per-MCP tool-map capture supplied by the API layer (backed
#: by the manager's running handles): mcp_id -> (name -> class map or
#: None, unavailable reason or None). Called inside the promote
#: transaction, before the snapshot is applied, so the capture is always
#: the pre-promotion tool list.
ToolMapProvider = Callable[[int], "tuple[dict[str, str] | None, str | None]"]


@dataclass(frozen=True)
class PromoteOutcome:
    """Detached result of a promote/rollback (safe after the session closes)."""

    revision_id: int
    content_hash: str
    state: str
    promoted_revision_id: int
    previous_promoted_revision_id: int | None
    catalog_revision: int
    hitl_recheck_status: str = "pending"
    hitl_recheck_at: str | None = None
    hitl_recheck_report: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CatalogRevisionInfo:
    """Detached revision row for the admin API."""

    id: int
    content_hash: str
    source: str
    state: str
    created_at: str | None
    promoted_at: str | None
    snapshot: list[dict[str, Any]]
    preflight_errors: list[str]
    diff: dict[str, Any]
    hitl_impact: list[dict[str, Any]]
    hitl_recheck_status: str = "pending"
    hitl_recheck_at: str | None = None
    hitl_recheck_report: dict[str, Any] = field(default_factory=dict)
    # Detail reads only: diff recomputed against the CURRENT promoted
    # pointer at read time (T25b folds the T25a stale-diff minor), plus
    # that pointer. The stored stage-time diff stays in ``diff``.
    current_diff: dict[str, Any] = field(default_factory=dict)
    current_promoted_revision_id: int | None = None


class CatalogKeyError(CatalogError):
    """Duplicate, immutable, or referenced key."""


class CatalogNotFoundError(CatalogKeyError):
    pass


class CatalogDuplicateError(CatalogKeyError):
    pass


class CatalogInUseError(CatalogKeyError):
    def __init__(self, blockers: list[str]) -> None:
        names = ", ".join(blockers)
        super().__init__(f"catalog entry is used by MCP(s): {names} and cannot be deleted")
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
        high_privilege=model.high_privilege,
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
            "high_privilege": getattr(row, "high_privilege", False),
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
        "high_privilege": payload["high_privilege"],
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
        await self.sync_on_startup(factory)
        await self.reload(factory)

    async def reload(self, factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("CatalogStore has no session factory")
        async with self._lock_for_current_loop():

            async def _load_snapshot(db: AsyncSession) -> dict[str, McpCatalogEntry]:
                entries: dict[str, McpCatalogEntry] = {}
                rows = (
                    (
                        await db.execute(
                            select(CatalogEntryRow).where(CatalogEntryRow.deleted.is_(False))
                        )
                    )
                    .scalars()
                    .all()
                )
                for row in rows:
                    try:
                        entries[row.key] = entry_from_row(row)
                    except Exception:  # noqa: BLE001 - one bad row must not stop startup
                        logger.warning("Ignoring invalid catalog row %s", row.key, exc_info=True)
                return entries

            # A revision is only meaningful when it describes the rows just
            # read; the shared helper re-reads until before/after match (see
            # ``db.revisioned.load_revisioned_snapshot``).
            entries, revision = await load_revisioned_snapshot(
                factory,
                CATALOG_RESOURCE,
                _load_snapshot,
                changed_error=lambda: CatalogError("catalog changed repeatedly while reloading"),
                label="MCP catalog",
                log=logger,
            )

            replace_catalog(entries)
            self._revision = revision
            self._loaded = True

    async def sync_on_startup(self, factory: async_sessionmaker[AsyncSession] | None = None) -> str:
        """Resolve the catalog, stage a revision if changed, maybe promote.

        Replacement for the pre-T25a seed-once step, with identical
        resolution semantics (see ``build_snapshot_payload``) but staged:

        * unchanged catalog (hash equals the latest revision): no new
          revision, no writes beyond ensuring the state row exists;
        * fresh install (no catalog rows of any kind and no MCP rows): the
          captured revision is preflighted and auto-promoted, applying the
          snapshot to ``mcp_catalog_entries`` -- today's seed-once path;
        * existing deployment, changed catalog: a ``staged`` revision is
          recorded and live rows are NOT touched.

        A preflight failure records a ``rejected`` revision with reasons
        and leaves live rows untouched; startup continues serving the
        promoted catalog. Returns ``"promoted"``, ``"staged"``,
        ``"rejected"``, or ``"unchanged"``.
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("CatalogStore has no session factory")
        shipped = load_catalog()
        try:
            async with factory() as db:
                async with db.begin():
                    state = await db.get(CatalogState, STATE_ID)
                    if state is None:
                        state = CatalogState(id=STATE_ID, revision=1)
                        db.add(state)
                        await db.flush()
                    rows = (await db.execute(select(CatalogEntryRow))).scalars().all()
                    live: dict[str, McpCatalogEntry] = {}
                    tombstoned: set[str] = set()
                    for row in rows:
                        if row.deleted:
                            tombstoned.add(row.key)
                            continue
                        try:
                            live[row.key] = entry_from_row(row)
                        except Exception:  # noqa: BLE001 - one bad row must not stop startup
                            logger.warning(
                                "Ignoring invalid catalog row %s", row.key, exc_info=True
                            )
                    payload = build_snapshot_payload(
                        shipped=shipped, live=live, tombstoned_keys=tombstoned
                    )
                    content_hash = snapshot_hash(payload)
                    latest = (
                        await db.execute(
                            select(CatalogRevision).order_by(CatalogRevision.id.desc()).limit(1)
                        )
                    ).scalar_one_or_none()
                    if latest is not None and latest.content_hash == content_hash:
                        return "unchanged"
                    mcp_count = (await db.execute(select(func.count(Mcp.id)))).scalar_one()
                    fresh_install = not rows and int(mcp_count) == 0
                    baseline = await self._diff_baseline(db, state, live)
                    diff = diff_snapshots(baseline, payload)
                    preflight = preflight_snapshot(payload)
                    hitl_impact = await self._hitl_impact(db, diff)
                    revision_row = CatalogRevision(
                        content_hash=content_hash,
                        snapshot=payload,
                        source=SOURCE_STARTUP_SYNC,
                        state=STATE_REJECTED if not preflight.ok else STATE_STAGED,
                        preflight_errors=preflight.errors,
                        diff=diff,
                        hitl_impact=hitl_impact,
                    )
                    db.add(revision_row)
                    await db.flush()
                    if not preflight.ok:
                        logger.error(
                            "Catalog revision %d rejected by startup preflight: %s",
                            revision_row.id,
                            "; ".join(preflight.errors),
                        )
                        await self._trim_revisions_locked(db)
                        return "rejected"
                    if fresh_install:
                        await self._apply_snapshot_locked(db, payload, actor="bootstrap")
                        state.promoted_revision_id = revision_row.id
                        revision_row.state = STATE_PROMOTED
                        revision_row.promoted_at = datetime.now(UTC)
                        # Fresh install: no MCP rows exist yet, so there is
                        # nothing to re-check; record the empty completed
                        # report instead of a forever-pending status (T25b).
                        now_iso = datetime.now(UTC).isoformat()
                        fresh_report = complete_report(
                            build_pending_report([], captured_at=now_iso),
                            {},
                            completed_at=now_iso,
                        )
                        revision_row.hitl_recheck_status = str(fresh_report["status"])
                        revision_row.hitl_recheck_at = datetime.now(UTC)
                        revision_row.hitl_recheck_report = fresh_report
                        await bump_revision(db, CATALOG_RESOURCE, int(state.revision))
                        logger.info(
                            "Promoted initial catalog revision %d (%d entries)",
                            revision_row.id,
                            len(payload),
                        )
                        await self._trim_revisions_locked(db)
                        return "promoted"
                    logger.info(
                        "Staged catalog revision %d (%d entries); promote via "
                        "POST /api/admin/mcp-catalog/revisions/%d/promote",
                        revision_row.id,
                        len(payload),
                        revision_row.id,
                    )
                    await self._trim_revisions_locked(db)
                    return "staged"
        except IntegrityError:
            logger.warning(
                "Concurrent catalog startup sync won the race; keeping its result",
                exc_info=True,
            )
            return "unchanged"

    async def _diff_baseline(
        self,
        db: AsyncSession,
        state: CatalogState,
        live: dict[str, McpCatalogEntry],
    ) -> list[dict[str, Any]]:
        """Baseline for preflight diffs: promoted snapshot, else live rows."""
        if state.promoted_revision_id is not None:
            promoted = await db.get(CatalogRevision, state.promoted_revision_id)
            if promoted is not None:
                return list(promoted.snapshot or [])
        return live_snapshot_payload(live)

    async def _hitl_impact(self, db: AsyncSession, diff: dict[str, Any]) -> list[dict[str, Any]]:
        """requires_hitl grants (incl. class grants) on changed/removed MCPs."""
        changed_keys = [str(c["key"]) for c in diff.get("changed", [])] + [
            str(key) for key in diff.get("removed", [])
        ]
        if not changed_keys:
            return []
        rows = (
            await db.execute(
                select(PolicyPermission, Mcp.catalog_key, Mcp.name)
                .join(Mcp, Mcp.id == PolicyPermission.mcp_id)
                .where(
                    PolicyPermission.requires_hitl.is_(True),
                    Mcp.catalog_key.in_(changed_keys),
                )
            )
        ).all()
        grant_rows = [
            {
                "catalog_key": catalog_key,
                "mcp_id": perm.mcp_id,
                "mcp_name": mcp_name,
                "policy_id": perm.policy_id,
                "tool_name": perm.tool_name,
                "tool_class": perm.tool_class,
            }
            for perm, catalog_key, mcp_name in rows
        ]
        return summarize_hitl_impact(diff, grant_rows)

    async def _apply_snapshot_locked(
        self, db: AsyncSession, payload: list[dict[str, Any]], *, actor: str
    ) -> None:
        """Materialize a preflighted snapshot into ``mcp_catalog_entries``.

        Upserts every snapshot entry (reviving tombstones) and tombstones
        live rows absent from the snapshot -- the same ``deleted`` retire
        mechanism ``delete()`` uses, minus its in-use blocker: MCPs whose
        catalog entry disappears keep serving their ``container_json``
        fallback snapshot (manager catalog-config resolution) until
        reconciled, which is today's orphan path, not a new mechanism.
        Caller holds the ``CatalogState`` row lock (or is the sole startup
        writer) and bumps the catalog revision in the same transaction.
        """
        state = await db.get(CatalogState, STATE_ID)
        if state is None:
            raise CatalogError("catalog has not been initialised")
        row_revision = int(state.revision) + 1
        entries: list[McpCatalogEntry] = []
        for item in payload:
            editable = {
                field: value
                for field, value in item.items()
                if field not in ("source", "seed_hash")
            }
            entry = validate_and_build(editable)
            entry = replace(
                entry,
                source=str(item.get("source") or "custom"),
                seed_hash=item.get("seed_hash"),
            )
            entries.append(entry)
        rows = (await db.execute(select(CatalogEntryRow))).scalars().all()
        by_key = {row.key: row for row in rows}
        snapshot_keys: set[str] = set()
        for entry in entries:
            snapshot_keys.add(entry.key)
            values = _row_values(entry, revision=row_revision, source=entry.source, actor=actor)
            values["seed_hash"] = entry.seed_hash
            row = by_key.get(entry.key)
            if row is None:
                db.add(CatalogEntryRow(**values))
            else:
                for field_name, value in values.items():
                    setattr(row, field_name, value)
        for key, row in by_key.items():
            if key not in snapshot_keys and not row.deleted:
                row.deleted = True
                row.revision = row_revision
                row.updated_by = actor
        await db.flush()

    async def list_revisions(
        self, factory: async_sessionmaker[AsyncSession] | None = None
    ) -> tuple[list[CatalogRevisionInfo], int | None, int | None]:
        """All revisions (oldest first) plus the promoted/previous pointer."""
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            rows = (
                (await db.execute(select(CatalogRevision).order_by(CatalogRevision.id)))
                .scalars()
                .all()
            )
            state = await db.get(CatalogState, STATE_ID)
            infos = [_revision_info(row) for row in rows]
            promoted_id = state.promoted_revision_id if state is not None else None
            previous_id = state.previous_promoted_revision_id if state is not None else None
            return infos, promoted_id, previous_id

    async def get_revision(
        self, revision_id: int, factory: async_sessionmaker[AsyncSession] | None = None
    ) -> CatalogRevisionInfo | None:
        """One revision with snapshot + preflight result, or ``None``.

        The returned info also carries ``current_diff``: the snapshot
        diffed against the CURRENT promoted pointer, recomputed on read
        (T25b). The stored stage-time diff remains in ``diff`` untouched;
        a read never writes.
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            row = await db.get(CatalogRevision, revision_id)
            if row is None:
                return None
            info = _revision_info(row)
            state = await db.get(CatalogState, STATE_ID)
            promoted_id = state.promoted_revision_id if state is not None else None
            if state is not None:
                baseline = await self._diff_baseline_for_promote(db, state)
            else:
                baseline = []
            fresh_diff = diff_snapshots(baseline, list(row.snapshot or []))
            return replace(
                info,
                current_diff=fresh_diff,
                current_promoted_revision_id=promoted_id,
            )

    async def promote(
        self,
        revision_id: int,
        *,
        actor: str,
        expected_revision: int | None = None,
        expected_promoted_revision_id: int | None = None,
        factory: async_sessionmaker[AsyncSession] | None = None,
        tool_map_provider: ToolMapProvider | None = None,
    ) -> PromoteOutcome:
        """Promote a staged/superseded revision through preflight + apply.

        Concurrency: the ``CatalogState`` singleton row is locked with
        ``FOR UPDATE`` via ``lock_revision`` -- the same row lock every
        catalog write takes. ``expected_revision`` (the catalog revision
        counter, bumped on every pointer move) and, when supplied,
        ``expected_promoted_revision_id`` are checked under that lock, so
        two concurrent promotes cannot both move the pointer from the same
        expectation; the loser applies nothing.
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        failure: PreflightResult | None = None
        outcome: PromoteOutcome | None = None
        applied = False
        async with factory() as db:
            async with db.begin():
                current, state = await self._lock_catalog_state(
                    db, expected_revision, expected_promoted_revision_id
                )
                outcome, failure, applied = await self._promote_locked(
                    db, state, current, revision_id, actor, tool_map_provider
                )
        if failure is not None:
            raise CatalogPreflightError(failure.errors)
        if outcome is None:
            raise RuntimeError("promote produced no outcome")
        if applied:
            await self._trim_revisions_after_promote(factory)
            await self.reload(factory)
        return outcome

    async def rollback(
        self,
        *,
        actor: str,
        expected_revision: int | None = None,
        expected_promoted_revision_id: int | None = None,
        factory: async_sessionmaker[AsyncSession] | None = None,
        tool_map_provider: ToolMapProvider | None = None,
    ) -> PromoteOutcome:
        """Promote the previous promoted revision (one-step rollback).

        Swaps the pointer pair: the revision rolled back *from* becomes the
        new ``previous``, so a second rollback re-promotes it (toggle).
        Same locking/preflight/apply path as ``promote``.
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        failure: PreflightResult | None = None
        outcome: PromoteOutcome | None = None
        applied = False
        async with factory() as db:
            async with db.begin():
                current, state = await self._lock_catalog_state(
                    db, expected_revision, expected_promoted_revision_id
                )
                target_id = state.previous_promoted_revision_id
                if target_id is None:
                    raise CatalogError("no previous promoted catalog revision to roll back to")
                outcome, failure, applied = await self._promote_locked(
                    db, state, current, target_id, actor, tool_map_provider
                )
        if failure is not None:
            raise CatalogPreflightError(failure.errors)
        if outcome is None:
            raise RuntimeError("rollback produced no outcome")
        if applied:
            await self._trim_revisions_after_promote(factory)
            await self.reload(factory)
        return outcome

    async def _trim_revisions_locked(self, db: AsyncSession) -> None:
        """Best-effort retention trim inside the caller transaction.

        Runs in a savepoint so a trim failure rolls back only the trim;
        the capture/promotion around it still commits (and startup sync
        re-derives the capture next boot regardless).
        """
        keep = _catalog_revision_keep()
        if keep <= 0:
            return
        try:
            async with db.begin_nested():
                await trim_old_catalog_revisions(db, keep_previous=keep)
        except Exception:  # noqa: BLE001 - retention must not fail the capture
            logger.exception("catalog_revision_trim_failed")

    async def _trim_revisions_after_promote(
        self, factory: async_sessionmaker[AsyncSession]
    ) -> None:
        """Best-effort retention trim after a committed promotion/rollback.

        The promotion is already applied when this runs (its transaction
        committed), so a trim failure is logged and swallowed rather than
        failing the promote the operator just completed; the next
        promotion or startup-sync capture retries the trim.
        """
        keep = _catalog_revision_keep()
        if keep <= 0:
            return
        try:
            async with factory() as db:
                async with db.begin():
                    await trim_old_catalog_revisions(db, keep_previous=keep)
        except Exception:  # noqa: BLE001 - retention must not fail the promote
            logger.exception("catalog_revision_trim_failed")

    async def _lock_catalog_state(
        self,
        db: AsyncSession,
        expected_revision: int | None,
        expected_promoted_revision_id: int | None,
    ) -> tuple[int, CatalogState]:
        """Lock the singleton row and check the optimistic expectations."""
        if expected_revision is None:
            current = await lock_revision(
                db, CATALOG_RESOURCE, None, missing_error=_missing_catalog
            )
        else:
            current = await lock_revision(
                db,
                CATALOG_RESOURCE,
                expected_revision,
                missing_error=_missing_catalog,
                conflict_error=_catalog_conflict,
            )
        state = await db.get(CatalogState, STATE_ID)
        if state is None:
            raise CatalogError("catalog has not been initialised")
        if expected_promoted_revision_id is not None:
            if state.promoted_revision_id != expected_promoted_revision_id:
                raise CatalogPromoteConflict(
                    expected_promoted_revision_id, state.promoted_revision_id
                )
        return current, state

    async def _promote_locked(
        self,
        db: AsyncSession,
        state: CatalogState,
        current: int,
        revision_id: int,
        actor: str,
        tool_map_provider: ToolMapProvider | None = None,
    ) -> tuple[PromoteOutcome, PreflightResult | None, bool]:
        """Preflight + apply + pointer move under the singleton lock.

        Returns ``(outcome, failure, applied)``. On preflight failure the
        revision is marked ``rejected`` (committed by the caller's
        transaction) and nothing else changes. Promoting the already-
        promoted revision is an idempotent no-op (``applied=False``).
        """
        revision_row = await db.get(CatalogRevision, revision_id)
        if revision_row is None:
            raise CatalogRevisionNotFoundError(f"catalog revision {revision_id} not found")
        if state.promoted_revision_id == revision_id:
            return (
                PromoteOutcome(
                    revision_id=revision_id,
                    content_hash=revision_row.content_hash,
                    state=STATE_PROMOTED,
                    promoted_revision_id=revision_id,
                    previous_promoted_revision_id=state.previous_promoted_revision_id,
                    catalog_revision=current,
                    hitl_recheck_status=revision_row.hitl_recheck_status or "pending",
                    hitl_recheck_at=(
                        revision_row.hitl_recheck_at.isoformat()
                        if revision_row.hitl_recheck_at
                        else None
                    ),
                    hitl_recheck_report=copy.deepcopy(revision_row.hitl_recheck_report or {}),
                ),
                None,
                False,
            )
        payload = list(revision_row.snapshot or [])
        preflight = preflight_snapshot(payload)
        baseline = await self._diff_baseline_for_promote(db, state)
        diff = diff_snapshots(baseline, payload)
        revision_row.preflight_errors = preflight.errors
        revision_row.diff = diff
        revision_row.hitl_impact = await self._hitl_impact(db, diff)
        if not preflight.ok:
            revision_row.state = STATE_REJECTED
            return (
                PromoteOutcome(
                    revision_id=revision_id,
                    content_hash=revision_row.content_hash,
                    state=STATE_REJECTED,
                    promoted_revision_id=state.promoted_revision_id or 0,
                    previous_promoted_revision_id=state.previous_promoted_revision_id,
                    catalog_revision=current,
                ),
                preflight,
                False,
            )
        # T25b: capture the pre-promotion tool maps BEFORE applying, inside
        # the same transaction, and persist them in the pending re-check
        # report on this row. The post-promotion comparison (API layer,
        # after the manager tick) reads only this persisted pre-image.
        recheck_report = await self._capture_recheck_locked(db, diff, tool_map_provider)
        revision_row.hitl_recheck_report = recheck_report
        revision_row.hitl_recheck_status = str(recheck_report["status"])
        recheck_done_at = (
            datetime.now(UTC) if recheck_report["status"] == RECHECK_COMPLETE else None
        )
        revision_row.hitl_recheck_at = recheck_done_at
        await self._apply_snapshot_locked(db, payload, actor=actor)
        old_promoted_id = state.promoted_revision_id
        if old_promoted_id is not None and old_promoted_id != revision_id:
            old_row = await db.get(CatalogRevision, old_promoted_id)
            if old_row is not None:
                old_row.state = STATE_SUPERSEDED
        state.previous_promoted_revision_id = old_promoted_id
        state.promoted_revision_id = revision_id
        revision_row.state = STATE_PROMOTED
        revision_row.promoted_at = datetime.now(UTC)
        new_revision = await bump_revision(db, CATALOG_RESOURCE, current)
        return (
            PromoteOutcome(
                revision_id=revision_id,
                content_hash=revision_row.content_hash,
                state=STATE_PROMOTED,
                promoted_revision_id=revision_id,
                previous_promoted_revision_id=old_promoted_id,
                catalog_revision=new_revision,
                hitl_recheck_status=str(recheck_report["status"]),
                hitl_recheck_at=(
                    recheck_done_at.isoformat() if recheck_done_at is not None else None
                ),
                hitl_recheck_report=copy.deepcopy(recheck_report),
            ),
            None,
            True,
        )

    async def _capture_recheck_locked(
        self,
        db: AsyncSession,
        diff: dict[str, Any],
        tool_map_provider: ToolMapProvider | None,
    ) -> dict[str, Any]:
        """Persist-ready pending re-check report with pre-promotion captures.

        Affected MCPs are the Mcp rows whose catalog_key the diff
        adds/removes/changes. Per MCP: the running tool name -> class map
        from the provider (None + reason when no handle is running here --
        never fabricated) and a snapshot of all the MCP's policy grants.
        With no affected MCPs the report completes immediately (nothing
        to compare); otherwise it stays pending for the API layer's
        post-tick completion.
        """
        changed_keys = (
            [str(c["key"]) for c in diff.get("changed", [])]
            + [str(key) for key in diff.get("removed", [])]
            + [str(key) for key in diff.get("added", [])]
        )
        captured_at = datetime.now(UTC).isoformat()
        if not changed_keys:
            return complete_report(
                build_pending_report([], captured_at=captured_at),
                {},
                completed_at=captured_at,
            )
        mcp_rows = (
            (
                await db.execute(
                    select(Mcp)
                    .where(Mcp.catalog_key.in_(changed_keys))
                    .order_by(Mcp.catalog_key, Mcp.id)
                )
            )
            .scalars()
            .all()
        )
        if not mcp_rows:
            return complete_report(
                build_pending_report([], captured_at=captured_at),
                {},
                completed_at=captured_at,
            )
        perm_rows = (
            (
                await db.execute(
                    select(PolicyPermission)
                    .where(PolicyPermission.mcp_id.in_([m.id for m in mcp_rows]))
                    .order_by(PolicyPermission.policy_id, PolicyPermission.id)
                )
            )
            .scalars()
            .all()
        )
        grants_by_mcp: dict[int, list[dict[str, Any]]] = {}
        for perm in perm_rows:
            grants_by_mcp.setdefault(perm.mcp_id, []).append(
                {
                    "policy_id": perm.policy_id,
                    "tool_name": perm.tool_name,
                    "tool_class": perm.tool_class,
                    "requires_hitl": bool(perm.requires_hitl),
                }
            )
        affected: list[dict[str, Any]] = []
        for mcp in mcp_rows:
            tools: dict[str, str] | None
            reason: str | None
            if tool_map_provider is None:
                tools, reason = (
                    None,
                    ("tool capture unavailable: no manager provider supplied for this promote"),
                )
            else:
                try:
                    tools, reason = tool_map_provider(mcp.id)
                except Exception as exc:  # noqa: BLE001 - recorded, never fabricated
                    logger.warning("recheck pre-capture failed for mcp %s", mcp.id, exc_info=True)
                    tools, reason = None, f"tool capture failed: {exc}"
            affected.append(
                {
                    "catalog_key": mcp.catalog_key,
                    "mcp_id": mcp.id,
                    "mcp_name": mcp.name,
                    "tools": tools,
                    "unavailable_reason": reason,
                    "grants": grants_by_mcp.get(mcp.id, []),
                }
            )
        return build_pending_report(affected, captured_at=captured_at)

    async def complete_recheck(
        self,
        revision_id: int,
        post_maps: dict[int, tuple[dict[str, str] | None, str | None]],
        factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> CatalogRevisionInfo:
        """Finalize a pending re-check with post-promotion tool maps.

        Idempotent: a revision whose re-check already settled (complete
        or unavailable) is returned unchanged, so the API layer's sync
        attempt and its background follow-up cannot double-finalize.
        """
        factory = factory or self._factory
        if factory is None:
            raise RuntimeError("session factory is not configured")
        async with factory() as db:
            async with db.begin():
                row = await db.get(CatalogRevision, revision_id)
                if row is None:
                    raise CatalogRevisionNotFoundError(f"catalog revision {revision_id} not found")
                if row.hitl_recheck_status in (RECHECK_COMPLETE, RECHECK_UNAVAILABLE):
                    return _revision_info(row)
                report = complete_report(
                    dict(row.hitl_recheck_report or {}),
                    post_maps,
                    completed_at=datetime.now(UTC).isoformat(),
                )
                row.hitl_recheck_report = report
                row.hitl_recheck_status = str(report["status"])
                row.hitl_recheck_at = datetime.now(UTC)
                await db.flush()
                return _revision_info(row)

    async def _diff_baseline_for_promote(
        self, db: AsyncSession, state: CatalogState
    ) -> list[dict[str, Any]]:
        if state.promoted_revision_id is not None:
            promoted = await db.get(CatalogRevision, state.promoted_revision_id)
            if promoted is not None:
                return list(promoted.snapshot or [])
        rows = (
            (await db.execute(select(CatalogEntryRow).where(CatalogEntryRow.deleted.is_(False))))
            .scalars()
            .all()
        )
        live: dict[str, McpCatalogEntry] = {}
        for row in rows:
            try:
                live[row.key] = entry_from_row(row)
            except Exception:  # noqa: BLE001 - mirror reload() tolerance
                logger.warning("Ignoring invalid catalog row %s", row.key, exc_info=True)
        return live_snapshot_payload(live)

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
                values = _row_values(entry, revision=current + 1, source="custom", actor=actor)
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
                    (
                        await db.execute(
                            select(Mcp.name)
                            .where(Mcp.catalog_key == key)
                            .order_by(Mcp.name)
                            .limit(20)
                        )
                    )
                    .scalars()
                    .all()
                )
                if blockers:
                    raise CatalogInUseError(list(blockers))
                row.deleted = True
                row.revision = current + 1
                row.updated_by = actor
                await bump_revision(db, CATALOG_RESOURCE, current)
        await self.reload(factory)


def _revision_info(row: CatalogRevision) -> CatalogRevisionInfo:
    return CatalogRevisionInfo(
        id=row.id,
        content_hash=row.content_hash,
        source=row.source,
        state=row.state,
        created_at=row.created_at.isoformat() if row.created_at else None,
        promoted_at=row.promoted_at.isoformat() if row.promoted_at else None,
        snapshot=list(row.snapshot or []),
        preflight_errors=list(row.preflight_errors or []),
        diff=dict(row.diff or {}),
        hitl_impact=list(row.hitl_impact or []),
        hitl_recheck_status=row.hitl_recheck_status or "pending",
        hitl_recheck_at=row.hitl_recheck_at.isoformat() if row.hitl_recheck_at else None,
        hitl_recheck_report=copy.deepcopy(row.hitl_recheck_report or {}),
    )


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
    await reload_on_revision_notification(
        store,
        revision,
        error_type=CatalogError,
        ignoring_label="catalog",
        reloaded_label="MCP catalog",
        warning_label="Catalog",
        log=logger,
    )


catalog_store = CatalogStore()
