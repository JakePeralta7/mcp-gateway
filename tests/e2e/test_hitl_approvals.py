"""E2E: HITL approval callbacks require signed, expiring decision tokens (C1).

The approve/reject endpoints are unauthenticated by design (an external
approver acts on webhook URLs), so every link must carry an HMAC token bound
to ``(approval id, action, expiry)``.  These tests attack that boundary:
forged, mismatched, expired and replayed tokens, plus the happy paths.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mcp_gateway.config import settings
from mcp_gateway.security.approval_tokens import sign_approval_token

APPROVE_BODY = {"approved_by": "alice"}
REJECT_BODY = {"rejection_reason": "not allowed", "rejected_by": "bob"}


@pytest.fixture(autouse=True)
def approval_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    """Pin the signing key so sign (test) and verify (app) never diverge."""
    monkeypatch.setattr(settings, "approval_secret", "unit-test-approval-secret")
    return "unit-test-approval-secret"


def _sign(
    approval_id: int, action: str, *, expires_at: datetime | None = None
) -> str:
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _run() -> str:
        async with session_factory() as db:
            return await sign_approval_token(
                db,
                approval_id=approval_id,
                action=action,
                expires_at=expires_at or datetime.now(UTC) + timedelta(minutes=5),
            )

    return asyncio.run(_run())


def _create_approval(*, expires_in: timedelta = timedelta(minutes=5)) -> int:
    """Insert a pending approval with minimal FK rows (no containers)."""
    from mcp_gateway.db.models import Agent, Mcp, Policy, ToolApproval, Workspace
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _run() -> int:
        async with session_factory() as db:
            ws = Workspace(name="hitl-ws", slug="hitl-ws")
            db.add(ws)
            await db.flush()

            mcp = Mcp(workspace_id=ws.id, name="hitl-mcp", catalog_key="everything")
            policy = Policy(workspace_id=ws.id, name="hitl-pol")
            agent = Agent(
                workspace_id=ws.id,
                name="hitl-agent",
                api_key_hash="0" * 64,
                key_prefix="mcpk_test",
            )
            db.add_all([mcp, policy, agent])
            await db.flush()

            approval = ToolApproval(
                agent_id=agent.id,
                policy_id=policy.id,
                mcp_id=mcp.id,
                tool_name="echo",
                arguments={"text": "hi"},
                args_hash="a" * 64,
                webhook_url="http://approver.test/hook",
                expires_at=datetime.now(UTC) + expires_in,
            )
            db.add(approval)
            await db.commit()
            return approval.id

    return asyncio.run(_run())


def _approval_row(approval_id: int):
    from mcp_gateway.db.models import ToolApproval
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _run():
        async with session_factory() as db:
            return await db.get(ToolApproval, approval_id)

    return asyncio.run(_run())


def _audit_rows() -> list[tuple[str, str, str | None]]:
    from tests.e2e.conftest import audit_rows_from_clickhouse

    return audit_rows_from_clickhouse()


def _decide(
    client: TestClient,
    approval_id: int,
    action: str,
    token: str,
    body: dict,
):
    return client.post(
        f"/api/approvals/{approval_id}/{action}",
        params={"token": token},
        json=body,
    )


# ---------------------------------------------------------------------------
# Token enforcement
# ---------------------------------------------------------------------------


def test_missing_token_is_rejected(client: TestClient) -> None:
    resp = client.post("/api/approvals/1/approve", json=APPROVE_BODY)
    assert resp.status_code == 422


def test_forged_signature_is_rejected(client: TestClient) -> None:
    # Right shape, right id/action/expiry — but the HMAC is garbage.
    forged = f"1.approve.{int((datetime.now(UTC) + timedelta(minutes=5)).timestamp())}.abc.Zm9yZ2Vk"
    resp = _decide(client, 1, "approve", forged, APPROVE_BODY)
    assert resp.status_code == 403


def test_malformed_token_is_rejected(client: TestClient) -> None:
    for bad in ("not-a-token", "1.2.3", "", "é"*10):
        resp = _decide(client, 1, "approve", bad, APPROVE_BODY)
        assert resp.status_code in (403, 422), (bad, resp.status_code)


def test_approve_link_cannot_reject(client: TestClient) -> None:
    token = _sign(1, "reject")
    resp = _decide(client, 1, "approve", token, APPROVE_BODY)
    assert resp.status_code == 403


def test_token_bound_to_other_approval_is_rejected(client: TestClient) -> None:
    token = _sign(7, "approve")
    resp = _decide(client, 8, "approve", token, APPROVE_BODY)
    assert resp.status_code == 403


def test_expired_token_is_gone(client: TestClient) -> None:
    token = _sign(1, "approve", expires_at=datetime.now(UTC) - timedelta(seconds=1))
    resp = _decide(client, 1, "approve", token, APPROVE_BODY)
    assert resp.status_code == 410


def test_valid_token_but_unknown_approval_is_404(client: TestClient) -> None:
    # Proves the token is checked *before* the row lookup: a valid token for
    # a deleted approval must not leak a different status code.
    token = _sign(987654, "approve")
    resp = _decide(client, 987654, "approve", token, APPROVE_BODY)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Decision flow
# ---------------------------------------------------------------------------


def test_approve_happy_path_and_single_use(client: TestClient) -> None:
    approval_id = _create_approval()
    token = _sign(approval_id, "approve")

    resp = _decide(client, approval_id, "approve", token, APPROVE_BODY)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "approved", "approval_id": approval_id}

    row = _approval_row(approval_id)
    assert row is not None
    assert row.status == "approved"
    assert row.approved_by == "alice"
    assert row.approved_at is not None

    # Replay: same valid token, second decision -> 409, row unchanged.
    replay = _decide(client, approval_id, "approve", token, APPROVE_BODY)
    assert replay.status_code == 409

    # A fresh reject token must not flip an already-decided approval either.
    reject_token = _sign(approval_id, "reject")
    late = _decide(client, approval_id, "reject", reject_token, REJECT_BODY)
    assert late.status_code == 409

    final_row = _approval_row(approval_id)
    assert final_row is not None and final_row.status == "approved"

    assert ("tool_approval_approved", "approver", "alice") in _audit_rows()


def test_reject_happy_path(client: TestClient) -> None:
    approval_id = _create_approval()
    token = _sign(approval_id, "reject")

    resp = _decide(client, approval_id, "reject", token, REJECT_BODY)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "rejected"

    row = _approval_row(approval_id)
    assert row is not None
    assert row.status == "rejected"
    assert row.approved_by == "bob"  # who decided, kept on the row
    assert row.rejection_reason == "not allowed"

    assert ("tool_approval_rejected", "approver", "bob") in _audit_rows()


def test_expired_approval_row_is_410_even_with_valid_token(
    client: TestClient,
) -> None:
    approval_id = _create_approval(expires_in=timedelta(minutes=-1))
    token = _sign(approval_id, "approve")  # token outlives the approval

    resp = _decide(client, approval_id, "approve", token, APPROVE_BODY)
    assert resp.status_code == 410
    row = _approval_row(approval_id)
    assert row is not None and row.status == "expired"
