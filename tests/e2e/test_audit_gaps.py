"""E2E: audit coverage for user agents, trusted CAs, and HITL requests.

The service-free source guards (operation registry, actor identity,
``normalize_event`` promotion) live in ``tests/static/test_audit_unit.py``.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    _clickhouse_target,
    bootstrap_and_login,
    create_oidc_user,
    create_workspace,
    login_oidc_user,
)

_PEM = "-----BEGIN CERTIFICATE-----\nZmFrZQ==\n-----END CERTIFICATE-----"


def test_admin_audit_rows_share_one_request_context(client: TestClient) -> None:
    bootstrap_and_login(client)
    admin_id = str(client.get("/api/me").json()["id"])
    created = client.post(
        "/api/admin/workspaces",
        json={"name": "audit-context-ws"},
        headers={
            "x-trace-id": "api-context-trace",
            "user-agent": "audit-context-agent",
        },
    )
    assert created.status_code == 201, created.text
    workspace_id = created.json()["id"]

    rows = client.get("/api/admin/audit", params={"operation": "workspace_created"}).json()["items"]
    row = next(item for item in rows if item["workspace_id"] == workspace_id)
    assert (row["actor_type"], row["actor_id"]) == ("admin", admin_id)
    assert row["user_agent"] == "audit-context-agent"

    import clickhouse_connect

    host, port, database = _clickhouse_target()
    ch = clickhouse_connect.get_client(host=host, port=port, database=database)
    try:
        traced = ch.query(
            "SELECT count() FROM audit_logs "
            "WHERE operation = 'workspace_created' AND trace_id = 'api-context-trace'"
        ).result_rows
        assert traced[0][0] >= 1
    finally:
        ch.close()


def test_user_agent_mutations_are_audited(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "audit-agent-ws")
    user = create_oidc_user(client, "audit-agent-user")
    added = client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": user["id"], "role": "admin"},
    )
    assert added.status_code == 201, added.text

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    created = client.post(
        "/api/user/agents",
        json={"name": "user-created-agent", "workspace_id": ws["id"], "policy_ids": []},
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]
    deleted = client.delete(f"/api/user/agents/{agent_id}")
    assert deleted.status_code == 204, deleted.text

    client.cookies.clear()
    bootstrap_and_login(client)
    for operation, action in (("agent_created", "create"), ("agent_deleted", "delete")):
        rows = client.get(
            "/api/admin/audit",
            params={"operation": operation, "workspace_id": ws["id"]},
        ).json()["items"]
        row = next(
            (r for r in rows if r["actor_type"] == "user" and r["actor_id"] == str(user["id"])),
            None,
        )
        assert row is not None, operation
        assert row["action"] == action
        assert row["dataset"] == "agent_change"
        assert row["object_name"] == "user-created-agent"
        assert row["details"]["agent_id"] == agent_id


def test_trusted_ca_mutations_are_audited(client: TestClient, tmp_path, monkeypatch) -> None:
    from mcp_gateway.config import settings

    monkeypatch.setattr(settings, "ca_bundle_path", str(tmp_path / "ca-bundle.pem"))
    bootstrap_and_login(client)
    created = client.post(
        "/api/admin/settings/trusted-cas",
        json={"name": "audit-root", "content": _PEM},
    )
    assert created.status_code == 201, created.text
    ca_id = created.json()["id"]
    deleted = client.delete(f"/api/admin/settings/trusted-cas/{ca_id}")
    assert deleted.status_code == 204, deleted.text

    for operation in ("trusted_ca_created", "trusted_ca_deleted"):
        rows = client.get("/api/admin/audit", params={"operation": operation}).json()["items"]
        row = next((r for r in rows if r["details"].get("ca_id") == ca_id), None)
        assert row is not None, operation
        assert row["actor_type"] == "admin"
        assert row["dataset"] == "configuration_change"
        assert row["object_name"] == "audit-root"
        assert row["details"]["fingerprint"]


def test_hitl_request_is_audited(client: TestClient, monkeypatch) -> None:
    from mcp_gateway.db.models import Agent, Mcp, Policy, Workspace
    from mcp_gateway.db.session import session_factory
    from mcp_gateway.proxy import hitl_approvals as hitl_approvals_module
    from mcp_gateway.proxy.audit import audit_request_context, bind_audit_identity
    from mcp_gateway.proxy.hitl_approvals import HitlApprovalService

    async def _no_webhook(**kwargs) -> None:
        return None

    monkeypatch.setattr(hitl_approvals_module, "send_approval_request", _no_webhook)
    bootstrap_and_login(client)
    assert session_factory is not None

    async def _trigger() -> tuple[int, int]:
        async with session_factory() as db:
            ws = Workspace(name="hitl-audit-ws", slug="hitl-audit-ws")
            db.add(ws)
            await db.flush()
            mcp = Mcp(workspace_id=ws.id, name="hitl-audit-mcp", catalog_key="everything")
            policy = Policy(workspace_id=ws.id, name="hitl-audit-pol")
            agent = Agent(
                workspace_id=ws.id,
                name="hitl-audit-agent",
                api_key_hash="0" * 64,
                key_prefix="mcpk_test",
            )
            db.add_all([mcp, policy, agent])
            await db.flush()
            scope = {
                "type": "http",
                "client": ("127.0.0.1", 1234),
                "headers": [(b"user-agent", b"hitl-test"), (b"x-trace-id", b"hitl-trace")],
            }
            with audit_request_context(scope):  # type: ignore[arg-type]
                bind_audit_identity(
                    actor_type="agent", actor_id=str(agent.id), actor_name=agent.name
                )
                # Gatekeeper defaults (300s timeout, empty base URL), as before.
                await HitlApprovalService(
                    manager=None,
                    db_factory=session_factory,
                    timeout_seconds=300.0,
                    approval_secret_provider=lambda: "unit-test-approval-secret",
                ).create_approval(
                    db=db,
                    agent_id=agent.id,
                    workspace_id=ws.id,
                    policy_id=policy.id,
                    mcp_id=mcp.id,
                    tool_name="echo",
                    arguments={"text": "hi"},
                    webhook_url="http://approver.test/hook",
                    agent_name=agent.name,
                    mcp_name=mcp.name,
                    policy_name=policy.name,
                )
            return ws.id, agent.id

    # Run in the app's event loop: the ClickHouse writer's async client is
    # bound to it, so a fresh asyncio.run loop would spool the row to disk.
    workspace_id, agent_id = client.portal.call(_trigger)
    rows = client.get(
        "/api/admin/audit",
        params={"operation": "tool_approval_requested", "workspace_id": workspace_id},
    ).json()["items"]
    assert len(rows) == 1
    row = rows[0]
    assert row["actor_type"] == "agent"
    assert row["actor_id"] == str(agent_id)
    assert row["ip"] == "127.0.0.1"
    assert row["user_agent"] == "hitl-test"
    assert row["dataset"] == "approval_decision"
    assert row["action"] == "request"
    assert row["tool"] == "echo"
    assert row["object_type"] == "approval"
    assert row["details"]["agent_name"] == "hitl-audit-agent"
