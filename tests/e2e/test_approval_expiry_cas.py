"""Approval expiry must be a compare-and-set, never a stale ORM overwrite."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from mcp_gateway.db.approvals import expire_pending_approval
from mcp_gateway.db.enums import ApprovalStatus
from mcp_gateway.db.models import Agent, Mcp, Policy, ToolApproval, Workspace
from mcp_gateway.db.session import session_factory


async def _seed(status: ApprovalStatus, expires_at: datetime, suffix: str) -> int:
    assert session_factory is not None
    async with session_factory() as db:
        workspace = Workspace(name=f"approval-cas-{suffix}", slug=f"approval-cas-{suffix}")
        db.add(workspace)
        await db.flush()

        mcp = Mcp(
            workspace_id=workspace.id,
            name=f"mcp-{suffix}",
            catalog_key="echo",
            container_json={},
            env={},
        )
        policy = Policy(workspace_id=workspace.id, name=f"policy-{suffix}")
        agent = Agent(
            workspace_id=workspace.id,
            name=f"agent-{suffix}",
            api_key_hash=hashlib.sha256(suffix.encode()).hexdigest(),
            key_prefix="mcpk_test",
        )
        db.add_all([mcp, policy, agent])
        await db.flush()

        approval = ToolApproval(
            agent_id=agent.id,
            policy_id=policy.id,
            mcp_id=mcp.id,
            tool_name="echo",
            arguments={"message": "hi"},
            args_hash="0" * 64,
            status=status,
            webhook_url="https://approver.example.com/decision",
            expires_at=expires_at,
        )
        db.add(approval)
        await db.commit()
        await db.refresh(approval)
        return approval.id


async def _status(approval_id: int) -> ApprovalStatus:
    assert session_factory is not None
    async with session_factory() as db:
        return await db.scalar(
            select(ToolApproval.status).where(ToolApproval.id == approval_id)
        )


async def _expire(approval_id: int) -> bool:
    assert session_factory is not None
    async with session_factory() as db:
        changed = await expire_pending_approval(db, approval_id)
        await db.commit()
        return changed


@pytest.mark.asyncio
async def test_expire_pending_approval_is_a_compare_and_set(fresh_db) -> None:
    run_id = uuid4().hex[:8]
    past = datetime.now(UTC) - timedelta(seconds=1)
    future = datetime.now(UTC) + timedelta(minutes=5)

    pending_id = await _seed(ApprovalStatus.PENDING, past, f"pending-{run_id}")
    approved_id = await _seed(ApprovalStatus.APPROVED, past, f"approved-{run_id}")
    future_id = await _seed(ApprovalStatus.PENDING, future, f"future-{run_id}")

    assert await _expire(pending_id) is True
    assert await _status(pending_id) == ApprovalStatus.EXPIRED

    # A decision committed a moment before expiry wins: the stale waiter must
    # not downgrade it to EXPIRED.
    assert await _expire(approved_id) is False
    assert await _status(approved_id) == ApprovalStatus.APPROVED

    assert await _expire(future_id) is False
    assert await _status(future_id) == ApprovalStatus.PENDING
