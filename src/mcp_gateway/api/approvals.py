"""API endpoints for HITL tool approval callbacks.

These endpoints have no session or API key: the caller is an external
approval system acting on the URLs shipped in a webhook payload.  Every URL
carries a one-time HMAC token bound to the approval id, action and expiry
(``mcp_gateway.security.approval_tokens``), which is verified *before* the
approval row is touched.  Single-use is enforced by the status transition —
a replayed decision gets 409.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.api.deps import get_auth_runtime
from mcp_gateway.api.schemas.approvals import ApproveRequest, RejectRequest
from mcp_gateway.audit.record import details, record_audit
from mcp_gateway.auth.runtime import AuthRuntime
from mcp_gateway.db.approvals import approval_status, expire_pending_approval
from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import ToolApproval
from mcp_gateway.db.session import get_session
from mcp_gateway.proxy.approval_notifier import CHANNEL, notifier
from mcp_gateway.security.approval_tokens import ApprovalTokenError, verify_approval_token

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


async def _verify_token(
    db: AsyncSession, *, secret: str, approval_id: int, action: str, token: str
) -> None:
    """Reject forged/mismatched/expired decision links before touching the row."""
    try:
        await verify_approval_token(
            db, secret=secret, approval_id=approval_id, action=action, token=token
        )
    except ApprovalTokenError as exc:
        raise HTTPException(
            status_code=410 if exc.kind == "expired" else 403,
            detail=exc.detail,
        ) from None


async def _decide(
    db: AsyncSession,
    request: Request,
    *,
    approval_id: int,
    action: str,
    token: str,
    actor: str,
    values: dict[str, Any],
    operation: str,
    extra_audit: dict[str, Any],
    runtime: AuthRuntime,
) -> dict[str, Any]:
    await _verify_token(
        db,
        secret=runtime.approval_secret,
        approval_id=approval_id,
        action=action,
        token=token,
    )

    stmt = (
        select(ToolApproval)
        .where(ToolApproval.id == approval_id)
        .options(selectinload(ToolApproval.mcp))
    )
    approval = (await db.execute(stmt)).scalar_one_or_none()
    if approval is None:
        raise HTTPException(status_code=404, detail="approval not found")

    # Capture the workspace from the eagerly loaded relationship *before* the
    # compare-and-set UPDATE. After a bulk UPDATE the ORM instance may lose its
    # loaded relationships, and re-loading here would need a greenlet context.
    workspace_id = approval.mcp.workspace_id

    if approval.status == ApprovalStatus.EXPIRED:
        raise HTTPException(status_code=410, detail="approval expired")
    if approval.status != ApprovalStatus.PENDING:
        raise HTTPException(
            status_code=409,
            detail=f"approval already {approval.status}",
        )

    # CAS expiry: never overwrite a decision that another replica committed
    # after this row was read. If the row is no longer PENDING, fall through to
    # the decision CAS below, which returns the accurate 409.
    if await expire_pending_approval(db, approval_id):
        await db.commit()
        raise HTTPException(status_code=410, detail="approval expired")

    # Compare-and-set on the status column: two racing decisions cannot both
    # apply, and a replayed token can never transition an approval twice.
    result = await db.execute(
        update(ToolApproval)
        .where(ToolApproval.id == approval_id, ToolApproval.status == ApprovalStatus.PENDING)
        .values(**values)
        .returning(ToolApproval.id)
    )
    if result.scalar_one_or_none() is None:
        await db.rollback()
        # A concurrent replica may have expired (instead of decided) the row
        # between our read and the CAS. Expiry is always 410, never a replay 409.
        if await approval_status(db, approval_id) == ApprovalStatus.EXPIRED:
            raise HTTPException(status_code=410, detail="approval expired")
        raise HTTPException(status_code=409, detail="approval already decided")

    # Broadcast the decision to every replica. pg_notify is delivered on
    # commit, so the waiter wakes even if it lives on another replica; local
    # waiters are also woken directly to avoid any delivery latency.
    await db.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": CHANNEL, "payload": str(approval_id)},
    )
    await db.commit()
    notifier.notify_local(approval_id)

    await record_audit(
        actor_type="approver",
        actor_id=actor,
        operation=operation,
        workspace_id=workspace_id,
        details=details(
            approval_id=approval_id,
            agent_id=approval.agent_id,
            mcp_id=approval.mcp_id,
            tool_name=approval.tool_name,
            actor=actor,
            **extra_audit,
        ),
    )

    return {"status": values["status"], "approval_id": approval_id}


@router.post("/{approval_id}/approve")
async def approve_tool_call(
    approval_id: int,
    body: ApproveRequest,
    request: Request,
    token: str = Query(..., min_length=1, max_length=256),
    db: AsyncSession = Depends(get_session),
    runtime: AuthRuntime = Depends(get_auth_runtime),
) -> dict:
    """Approve a pending tool call. Called by external approval system via webhook."""
    return await _decide(
        db,
        request,
        approval_id=approval_id,
        action="approve",
        token=token,
        actor=body.approved_by,
        values={
            "status": ApprovalStatus.APPROVED,
            "approved_by": body.approved_by,
            "approved_at": datetime.now(UTC),
        },
        operation="tool_approval_approved",
        extra_audit={"approved_by": body.approved_by},
        runtime=runtime,
    )


@router.post("/{approval_id}/reject")
async def reject_tool_call(
    approval_id: int,
    body: RejectRequest,
    request: Request,
    token: str = Query(..., min_length=1, max_length=256),
    db: AsyncSession = Depends(get_session),
    runtime: AuthRuntime = Depends(get_auth_runtime),
) -> dict:
    """Reject a pending tool call. Called by external approval system via webhook."""
    return await _decide(
        db,
        request,
        approval_id=approval_id,
        action="reject",
        token=token,
        actor=body.rejected_by,
        values={
            "status": ApprovalStatus.REJECTED,
            "approved_by": body.rejected_by,
            "approved_at": datetime.now(UTC),
            "rejection_reason": body.rejection_reason,
        },
        operation="tool_approval_rejected",
        extra_audit={
            "rejected_by": body.rejected_by,
            "rejection_reason": body.rejection_reason,
        },
        runtime=runtime,
    )
