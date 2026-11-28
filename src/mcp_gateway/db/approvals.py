"""Conditional helpers for HITL approval state transitions.

Approval expiry must be a compare-and-set, not a read followed by an ORM write:
a waiter that observed ``PENDING`` just before expiry must never overwrite a
decision committed on another replica a moment later.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import ToolApproval


async def expire_pending_approval(db: AsyncSession, approval_id: int) -> bool:
    """Mark a still-pending, expired approval as expired.

    Returns ``True`` when this call performed the transition. The caller owns
    the transaction and decides when to commit. Rows that were already
    approved/rejected/expired are left untouched.
    """
    result = await db.execute(
        update(ToolApproval)
        .where(
            ToolApproval.id == approval_id,
            ToolApproval.status == ApprovalStatus.PENDING,
            ToolApproval.expires_at <= datetime.now(UTC),
        )
        .values(status=ApprovalStatus.EXPIRED)
        .returning(ToolApproval.id)
    )
    return result.scalar_one_or_none() is not None


async def approval_status(db: AsyncSession, approval_id: int) -> ApprovalStatus | None:
    """Read the committed status, e.g. after a failed compare-and-set.

    Used to distinguish an approval another replica expired (410) from one it
    already decided (409). A fresh read avoids the stale ORM instance captured
    before the bulk UPDATE.
    """
    return await db.scalar(select(ToolApproval.status).where(ToolApproval.id == approval_id))
