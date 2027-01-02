"""E2E: HITL approval callbacks require signed, expiring decision tokens (C1).

The approve/reject endpoints are unauthenticated by design (an external
approver acts on webhook URLs), so every link must carry an HMAC token bound
to ``(approval id, action, expiry)``.  These tests attack that boundary:
forged, mismatched, expired and replayed tokens, plus the happy paths.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.security.approval_tokens import sign_approval_token
from tests.e2e.conftest import (
    McpClient,
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_workspace,
    wait_mcp_status,
)

APPROVE_BODY = {"approved_by": "alice"}
REJECT_BODY = {"rejection_reason": "not allowed", "rejected_by": "bob"}


_APPROVAL_SECRET = "unit-test-approval-secret"


@pytest.fixture(autouse=True)
def approval_secret(client: TestClient, runtime_config) -> str:
    """Pin the signing key so sign (test) and verify (app) never diverge."""
    runtime_config(approval_secret=_APPROVAL_SECRET)
    return _APPROVAL_SECRET


def _sign(approval_id: int, action: str, *, expires_at: datetime | None = None) -> str:
    from app.db.session import session_factory

    assert session_factory is not None

    async def _run() -> str:
        async with session_factory() as db:
            return await sign_approval_token(
                db,
                secret=_APPROVAL_SECRET,
                approval_id=approval_id,
                action=action,
                expires_at=expires_at or datetime.now(UTC) + timedelta(minutes=5),
            )

    return asyncio.run(_run())


def _create_approval(*, expires_in: timedelta = timedelta(minutes=5)) -> int:
    """Insert a pending approval with minimal FK rows (no containers)."""
    from app.db.models import Agent, Mcp, Policy, ToolApproval, Workspace
    from app.db.session import session_factory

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
    from app.db.models import ToolApproval
    from app.db.session import session_factory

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
    for bad in ("not-a-token", "1.2.3", "", "é" * 10):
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


# ---------------------------------------------------------------------------
# Gatekeeper fail-closed behaviour (wildcard grants + missing webhook)
# ---------------------------------------------------------------------------

WEBHOOK_URL = "https://approver.example/hook"


def _setup_hitl_stack(
    client: TestClient,
    prefix: str,
    perm_specs: list[tuple[str | None, bool]],
    webhook_url: str | None = None,
) -> dict:
    """Connected MCP + policy + agent; returns stack incl. the echo tool name.

    ``perm_specs`` are ``(tool_name, requires_hitl)`` pairs for this MCP;
    ``tool_name=None`` is a wildcard (whole-MCP) permission.
    """
    bootstrap_and_login(client)
    ws = create_workspace(client, f"{prefix}-ws")
    mcp = create_mcp(client, f"{prefix}-mcp", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected")

    body: dict = {
        "name": f"{prefix}-pol",
        "workspace_id": ws["id"],
        "permissions": [
            {"mcp_id": mcp["id"], "tool_name": tool, "requires_hitl": hitl}
            for tool, hitl in perm_specs
        ],
    }
    if webhook_url:
        body["hitl_webhook_url"] = webhook_url
    resp = client.post("/api/admin/policies", json=body)
    assert resp.status_code == 201, resp.text
    policy = resp.json()

    agent = create_agent(client, f"{prefix}-agent", [policy["id"]], ws["id"])
    mcp_client = McpClient(client, agent["api_key"], agent["guid"])
    mcp_client.initialize()
    mcp_client.initialized()
    result, _ = mcp_client.request("tools/list", {})
    echo_name = next(t["name"] for t in result["result"]["tools"] if t["name"].endswith("__echo"))
    return {
        "workspace": ws,
        "mcp": mcp,
        "policy": policy,
        "agent": agent,
        "mcp_client": mcp_client,
        "echo_name": echo_name,
    }


def _pending_approval_id(tool_name: str) -> int | None:
    from sqlalchemy import select

    from app.db.enums import ApprovalStatus
    from app.db.models import ToolApproval
    from app.db.session import session_factory

    assert session_factory is not None

    async def _run() -> int | None:
        async with session_factory() as db:
            stmt = (
                select(ToolApproval.id)
                .where(
                    ToolApproval.tool_name == tool_name,
                    ToolApproval.status == ApprovalStatus.PENDING,
                )
                .order_by(ToolApproval.id.desc())
                .limit(1)
            )
            return (await db.execute(stmt)).scalar_one_or_none()

    return asyncio.run(_run())


def _approve_in_db(approval_id: int) -> None:
    """Record an approval directly (the HTTP decision flow is covered above)."""
    from app.db.enums import ApprovalStatus
    from app.db.models import ToolApproval
    from app.db.session import session_factory

    assert session_factory is not None

    async def _run() -> None:
        async with session_factory() as db:
            row = await db.get(ToolApproval, approval_id)
            assert row is not None
            row.status = ApprovalStatus.APPROVED
            row.approved_by = "e2e-test"
            row.approved_at = datetime.now(UTC)
            await db.commit()

    asyncio.run(_run())


def _mark_permission_hitl(policy_id: int, mcp_id: int, tool_name: str) -> None:
    """Flip a permission's HITL flag directly, bypassing API validation.

    Simulates a legacy row written before webhook-required validation
    existed (or edited out of band).
    """
    from sqlalchemy import select

    from app.db.models import PolicyPermission
    from app.db.session import session_factory

    assert session_factory is not None

    async def _run() -> None:
        async with session_factory() as db:
            stmt = select(PolicyPermission).where(
                PolicyPermission.policy_id == policy_id,
                PolicyPermission.mcp_id == mcp_id,
                PolicyPermission.tool_name == tool_name,
            )
            row = (await db.execute(stmt)).scalar_one()
            row.requires_hitl = True
            await db.commit()

    asyncio.run(_run())


def _audit_operations_for_reason(reason: str) -> list[str]:
    import clickhouse_connect

    from tests.e2e.conftest import _clickhouse_target

    host, port, database = _clickhouse_target()
    ch = clickhouse_connect.get_client(host=host, port=port, database=database)
    result = ch.query(
        "SELECT operation FROM audit_logs WHERE reason = {reason:String}",
        parameters={"reason": reason},
    )
    return [row[0] for row in result.result_rows]


def test_wildcard_hitl_grant_requires_approval_before_execution(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wildcard (whole-MCP) HITL permission must route through approval.

    The gatekeeper membership test previously missed ``(mcp_id, "*")``
    entries, so the tool executed immediately with no approval at all.
    """
    from app.proxy import hitl_approvals as hitl_module

    requested = threading.Event()
    original_record_audit = hitl_module.record_audit

    async def _observed_record_audit(*args: object, **kwargs: object) -> object:
        result = await original_record_audit(*args, **kwargs)
        if kwargs.get("operation") == "tool_approval_requested":
            requested.set()
        return result

    monkeypatch.setattr(hitl_module, "record_audit", _observed_record_audit)

    stack = _setup_hitl_stack(client, "hitl-wild", [(None, True)], webhook_url=WEBHOOK_URL)
    mcp_client: McpClient = stack["mcp_client"]
    outcome: dict = {}

    def _call() -> None:
        try:
            outcome["result"], _ = mcp_client.request(
                "tools/call",
                {
                    "name": stack["echo_name"],
                    "arguments": {"message": "wild-secret"},
                },
            )
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion after join
            outcome["error"] = exc

    thread = threading.Thread(target=_call, daemon=True)
    thread.start()

    assert requested.wait(timeout=60), "no HITL approval was requested for wildcard grant"
    approval_id = _pending_approval_id("echo")
    assert approval_id is not None, "no pending HITL approval row exists"

    # No execution without a decision: the call stays blocked in the gatekeeper.
    assert thread.is_alive()
    assert "result" not in outcome

    _approve_in_db(approval_id)
    thread.join(timeout=60)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    call_result = outcome["result"]["result"]
    assert not call_result.get("isError")
    assert "wild-secret" in call_result["content"][0]["text"]

    assert any(op == "tool_approval_requested" for op, _, _ in _audit_rows()), _audit_rows()


def test_hitl_without_webhook_requires_confirm(client: TestClient) -> None:
    """D5: no covering webhook => confirm=true proceeds, otherwise deny coded.

    The permission's HITL flag is flipped directly in the DB (a legacy
    pre-validation row). Without confirm the call denies
    hitl_confirm_required and never executes; with confirm=true it runs
    (confirm stripped before forwarding) and no approval is requested.
    """
    from app.proxy.rbac import invalidate_grant_cache

    stack = _setup_hitl_stack(client, "hitl-noweb", [("echo", False)], webhook_url=None)
    _mark_permission_hitl(stack["policy"]["id"], stack["mcp"]["id"], "echo")
    asyncio.run(invalidate_grant_cache(stack["agent"]["id"]))

    result, _ = stack["mcp_client"].request(
        "tools/call",
        {"name": stack["echo_name"], "arguments": {"message": "noweb-secret"}},
    )
    call_result = result["result"]
    assert call_result.get("isError") is True
    text = call_result["content"][0]["text"]
    assert "confirm" in text
    assert "noweb-secret" not in text  # the tool never executed
    assert "tool_call_denied" in _audit_operations_for_reason("hitl_confirm_required")

    result, _ = stack["mcp_client"].request(
        "tools/call",
        {
            "name": stack["echo_name"],
            "arguments": {"message": "confirm-secret", "confirm": True},
        },
    )
    call_result = result["result"]
    assert not call_result.get("isError"), call_result
    assert "confirm-secret" in call_result["content"][0]["text"]
