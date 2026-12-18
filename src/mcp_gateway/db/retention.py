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

Catalog-revision retention lives with the catalog lifecycle in
``mcps.catalog_store`` (``trim_old_catalog_revisions`` /
``select_catalog_revision_trim_ids``).

Index note: ``mcp_connection_events.ts`` is indexed, so its sweep is cheap.
``tool_approvals`` has no ``created_at``/``approved_at`` index yet, so the
approvals sweep seq-scans that table; acceptable at current scale, and a
follow-up migration can add the index (tracked in the Task 11 report).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import McpConnectionEvent, ToolApproval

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
