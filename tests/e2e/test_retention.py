"""E2E: retention purges for approvals/connection events + keys_hash audit rows.

Approvals: a decided approval older than the cutoff loses its stored
arguments (emptied to ``{}`` — the column is NOT NULL) while the row and its
metadata survive; pending and recent approvals are untouched.
Connection events: rows older than the cutoff are deleted.
Audit: a writer in ``keys_hash`` mode writes rows whose details carry only
argument keys + hash, never the values.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.db.enums import ApprovalStatus, MCPEventPhase, MCPEventStatus
from mcp_gateway.db.models import Agent, Mcp, McpConnectionEvent, Policy, ToolApproval, Workspace
from mcp_gateway.db.retention import (
    purge_decided_approval_arguments,
    purge_old_connection_events,
)
from mcp_gateway.db.session import session_factory
from mcp_gateway.proxy.audit import hash_args
from tests.e2e.conftest import _clickhouse_target


async def _seed_approval(
    *,
    suffix: str,
    status: ApprovalStatus,
    created_at: datetime,
    approved_at: datetime | None,
) -> int:
    assert session_factory is not None
    async with session_factory() as db:
        workspace = Workspace(name=f"retention-{suffix}", slug=f"retention-{suffix}")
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
            arguments={"message": "secret-hi"},
            args_hash="0" * 64,
            status=status,
            webhook_url="https://approver.example.com/decision",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            approved_by="alice" if approved_at is not None else None,
            approved_at=approved_at,
            created_at=created_at,
            updated_at=created_at,
        )
        db.add(approval)
        await db.commit()
        await db.refresh(approval)
        return approval.id


async def _purge_approvals(days: int) -> int:
    assert session_factory is not None
    async with session_factory() as db:
        return await purge_decided_approval_arguments(db, retention_days=days)


async def _get_approval(approval_id: int) -> ToolApproval:
    assert session_factory is not None
    async with session_factory() as db:
        approval = await db.get(ToolApproval, approval_id)
        assert approval is not None
        await db.refresh(approval)
        return approval


async def test_approval_arguments_purge_keeps_rows_and_pending(fresh_db) -> None:
    run_id = uuid4().hex[:8]
    now = datetime.now(UTC)
    old_pending = await _seed_approval(
        suffix=f"old-pending-{run_id}",
        status=ApprovalStatus.PENDING,
        created_at=now - timedelta(days=100),
        approved_at=None,
    )
    recent_decided = await _seed_approval(
        suffix=f"recent-{run_id}",
        status=ApprovalStatus.REJECTED,
        created_at=now - timedelta(days=1),
        approved_at=now - timedelta(days=1),
    )
    decided_id = await _seed_approval(
        suffix=f"decided-{run_id}",
        status=ApprovalStatus.APPROVED,
        created_at=now - timedelta(days=100),
        approved_at=now - timedelta(days=100),
    )

    # Explicit 0 (the deliberate retain-forever opt-out) purges nothing.
    assert await _purge_approvals(0) == 0
    assert (await _get_approval(decided_id)).arguments == {"message": "secret-hi"}

    purged = await _purge_approvals(90)
    assert purged == 1

    decided = await _get_approval(decided_id)
    assert decided.arguments == {}
    # Row metadata is kept intact.
    assert decided.status == ApprovalStatus.APPROVED
    assert decided.approved_by == "alice"
    assert decided.tool_name == "echo"

    # Pending approvals still need their arguments for HITL execution.
    assert (await _get_approval(old_pending)).arguments == {"message": "secret-hi"}
    # Recently decided approvals are inside the retention window.
    assert (await _get_approval(recent_decided)).arguments == {"message": "secret-hi"}

    # Idempotent: a second sweep finds nothing left to purge.
    assert await _purge_approvals(90) == 0

    # Connection events: old rows deleted, recent rows kept (same sweep run
    # shape; kept in this test because pytest-asyncio loop binding on Windows
    # makes a second async DB test in one file flaky).
    old_event_id = await _seed_connection_event(
        suffix=f"old-{run_id}", ts=now - timedelta(days=100)
    )
    recent_event_id = await _seed_connection_event(
        suffix=f"recent-{run_id}", ts=now - timedelta(days=1)
    )
    async with session_factory() as db:
        assert await purge_old_connection_events(db, retention_days=0) == 0
        assert await purge_old_connection_events(db, retention_days=90) == 1
        remaining = set(
            (
                await db.execute(
                    select(McpConnectionEvent.id).where(
                        McpConnectionEvent.id.in_([old_event_id, recent_event_id])
                    )
                )
            )
            .scalars()
            .all()
        )
    assert remaining == {recent_event_id}


async def _seed_connection_event(*, suffix: str, ts: datetime) -> int:
    assert session_factory is not None
    async with session_factory() as db:
        workspace = Workspace(name=f"conn-{suffix}", slug=f"conn-{suffix}")
        db.add(workspace)
        await db.flush()
        mcp = Mcp(
            workspace_id=workspace.id,
            name=f"mcp-{suffix}",
            catalog_key="echo",
            container_json={},
            env={},
        )
        db.add(mcp)
        await db.flush()
        event = McpConnectionEvent(
            mcp_id=mcp.id,
            ts=ts,
            operation="connect",
            status=MCPEventStatus.OK,
            phase=MCPEventPhase.CONNECTED,
            code="ok",
            message="connected",
            created_at=ts,
            updated_at=ts,
        )
        db.add(event)
        await db.commit()
        await db.refresh(event)
        return event.id


async def test_keys_hash_writer_row_reaches_clickhouse_reduced(fresh_db, tmp_path: Path) -> None:
    host, port, database = _clickhouse_target()
    writer = ClickHouseAuditWriter(
        url=f"http://{host}:{port}",
        database=database,
        spool_path=tmp_path / "spool.jsonl",
        arguments_mode="keys_hash",
    )
    arguments = {"message": "hello", "secret": "s3cr3t-value"}
    try:
        await writer.init()
        await writer.insert(
            actor_type="agent",
            actor_id="7",
            actor_name="retention-agent",
            operation="tool_call",
            status="ok",
            details={
                "tool": "echo",
                "mcp_name": "audit-everything",
                "arguments": arguments,
            },
            workspace_id=None,
        )
    finally:
        await writer.close()

    import clickhouse_connect

    client = clickhouse_connect.get_client(host=host, port=port, database=database)
    try:
        result = client.query(
            "SELECT details FROM audit_logs WHERE operation = 'tool_call' "
            "AND actor_name = 'retention-agent'"
        )
        assert len(result.result_rows) == 1
        details = json.loads(result.result_rows[0][0])
    finally:
        client.close()

    assert details["arg_keys"] == ["message", "secret"]
    assert details["args_hash"] == hash_args(arguments)
    assert "arguments" not in details
    assert "s3cr3t-value" not in json.dumps(details)
