"""Retention purges for Postgres tables that otherwise grow forever.

Two sweeps. Their settings defaults are both 90 days (D7);
``retention_days <= 0`` is a no-op, so 0 is a deliberate operator opt-out:

* ``purge_decided_approval_arguments`` — empties ``ToolApproval.arguments``
  (the JSONB is ``nullable=False``, so "purged" means ``{}``, not SQL NULL)
  for terminal approvals older than the cutoff. The row and all metadata
  (status, approver, timestamps, ``args_hash``) are kept; pending approvals
  are never touched because HITL execution still needs their arguments.
* ``purge_old_connection_events`` — deletes ``McpConnectionEvent`` rows older
  than the cutoff, keyed on the indexed ``ts`` column.

Both are bulk ``UPDATE``/``DELETE`` statements, so every replica can run the
same sweep concurrently without coordination: a row already purged by a peer
simply no longer matches. Commits are the caller's transaction boundary —
these helpers commit like ``auth.sessions.purge_expired_sessions`` and
return the number of affected rows for logging.

``trim_old_catalog_revisions`` is the catalog-revision counterpart (DP8):
it keeps the currently promoted revision plus the newest ``keep_previous``
eligible revisions and deletes older ones. Unlike the two sweeps above it
does not commit (the caller owns the transaction) and it runs on the
catalog lifecycle path (promotion/rollback, startup-sync capture), not on
the periodic loop. The promoted pointer, the one-step-rollback pointer,
the latest revision (the startup-sync hash anchor), staged revisions
(operator work product awaiting promotion) and any revision with an
in-flight HITL re-check are pinned and never deleted.

Index note: ``mcp_connection_events.ts`` is indexed, so its sweep is cheap.
``tool_approvals`` has no ``created_at``/``approved_at`` index yet, so the
approvals sweep seq-scans that table; acceptable at current scale, and a
follow-up migration can add the index (tracked in the Task 11 report).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import CatalogRevision, CatalogState, McpConnectionEvent, ToolApproval
from mcp_gateway.db.revisioned import STATE_ID
from mcp_gateway.mcps.catalog_revisions import STATE_STAGED
from mcp_gateway.mcps.hitl_recheck import RECHECK_PENDING

logger = logging.getLogger(__name__)


async def purge_decided_approval_arguments(
    db: AsyncSession,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """Empty stored arguments of decided approvals older than the cutoff.

    "Decided" means any terminal status (approved/rejected/expired/failed);
    pending approvals keep their arguments because execution may still need
    them. Age is measured from ``approved_at`` when present, else
    ``created_at``. Returns the number of rows purged; 0 when disabled.
    """
    if retention_days <= 0:
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=int(retention_days))
    decided_at = func.coalesce(ToolApproval.approved_at, ToolApproval.created_at)
    result = await db.execute(
        update(ToolApproval)
        .where(
            ToolApproval.status != ApprovalStatus.PENDING,
            decided_at < cutoff,
            ToolApproval.arguments != {},
        )
        .values(arguments={})
        .returning(ToolApproval.id)
    )
    purged = len(result.scalars().all())
    await db.commit()
    if purged:
        logger.info(
            "approval_arguments_purged",
            extra={"count": purged, "retention_days": int(retention_days)},
        )
    return purged


async def purge_old_connection_events(
    db: AsyncSession,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """Delete MCP connection events older than the cutoff (indexed ``ts``)."""
    if retention_days <= 0:
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=int(retention_days))
    result = await db.execute(
        delete(McpConnectionEvent)
        .where(McpConnectionEvent.ts < cutoff)
        .returning(McpConnectionEvent.id)
    )
    deleted = len(result.scalars().all())
    await db.commit()
    if deleted:
        logger.info(
            "connection_events_purged",
            extra={"count": deleted, "retention_days": int(retention_days)},
        )
    return deleted


async def run_retention_sweep(
    db: AsyncSession,
    *,
    approval_retention_days: int,
    connection_event_retention_days: int,
) -> dict[str, int]:
    """Run both enabled sweeps against one session; returns affected counts."""
    counts = {
        "approval_arguments": await purge_decided_approval_arguments(
            db, retention_days=approval_retention_days
        ),
        "connection_events": await purge_old_connection_events(
            db, retention_days=connection_event_retention_days
        ),
    }
    return counts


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
