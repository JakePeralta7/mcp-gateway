"""E2E: Audit log records for admin and agent actions."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    ADMIN_USER,
    McpClient,
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_policy,
    create_workspace,
    wait_mcp_status,
)


def test_admin_actions_recorded(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "audit-admin-ws")

    resp = client.get("/api/admin/audit")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] > 0
    assert data["status_counts"]
    assert sum(data["status_counts"].values()) == data["total"]
    operations = [item["operation"] for item in data["items"]]
    assert "admin_bootstrapped" in operations or "admin_login" in operations

    boot = next((i for i in data["items"] if i["operation"] == "admin_bootstrapped"), None)
    if boot is not None:
        assert boot["dataset"] == "authentication"
        assert boot["action"] == "bootstrap"
        assert boot["object_type"] == "admin_user"
        assert boot["object_name"] == ADMIN_USER
        assert boot["actor_type"] == "system"
        assert boot["actor_name"] == ADMIN_USER
        assert "username" not in boot["details"]


def test_envelope_derived_for_configuration_events(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "audit-envelope-ws")
    mcp = create_mcp(client, "audit-envelope-mcp", ws["id"])

    items = client.get(
        f"/api/admin/audit?workspace_id={ws['id']}&limit=200"
    ).json()["items"]

    ws_row = next(i for i in items if i["operation"] == "workspace_created")
    assert (ws_row["dataset"], ws_row["category"], ws_row["action"]) == (
        "workspace_change",
        "configuration",
        "create",
    )
    assert ws_row["object_type"] == "workspace"
    assert ws_row["object_id"] == str(ws["id"])
    assert ws_row["object_name"] == "audit-envelope-ws"
    assert ws_row["actor_type"] == "admin"
    assert ws_row["actor_name"] == ADMIN_USER
    assert ws_row["severity"] == "info"
    assert "workspace_id" not in ws_row["details"]

    mcp_row = next(i for i in items if i["operation"] == "mcp_created")
    assert (mcp_row["dataset"], mcp_row["action"]) == ("mcp_change", "create")
    assert mcp_row["object_type"] == "mcp"
    assert mcp_row["object_id"] == str(mcp["id"])
    assert mcp_row["object_name"] == "audit-envelope-mcp"
    assert mcp_row["mcp_id"] == mcp["id"]
    assert mcp_row["mcp_name"] == "audit-envelope-mcp"
    assert "mcp_id" not in mcp_row["details"]
    assert "mcp_name" not in mcp_row["details"]


def test_tool_call_recorded(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "audit-tool-ws")
    mcp = create_mcp(client, "audit-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client, "audit-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    agent = create_agent(client, "audit-agent", [policy["id"]], ws["id"])

    mcp_client = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    echo_name = next(n for n in tool_names if n.endswith("__echo"))

    mcp_client.request("tools/call", {"name": echo_name, "arguments": {"message": "hi"}})

    resp = client.get(f"/api/admin/audit?workspace_id={ws['id']}")
    assert resp.status_code == 200
    items = resp.json()["items"]
    tool_ops = [i for i in items if i["operation"] == "tool_call"]
    assert len(tool_ops) >= 1
    row = tool_ops[0]
    assert row["tool"] == "echo"
    assert row["dataset"] == "tool_activity"
    assert row["action"] == "call"
    assert row["severity"] == "info"
    assert row["mcp_id"] == mcp["id"]
    assert row["mcp_name"] == "audit-everything"
    assert row["object_type"] == "tool"
    assert isinstance(row["actor_name"], str) and row["actor_name"]
    assert isinstance(row["duration_ms"], int)
    # Promoted keys are columns now.
    assert "tool" not in row["details"]
    assert "mcp_id" not in row["details"]
    assert row["details"]["arguments"] == {"message": "hi"}


def test_audit_filterable_by_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws1 = create_workspace(client, "audit-filter-ws-1")
    ws2 = create_workspace(client, "audit-filter-ws-2")

    create_mcp(client, "af-mcp-1", ws1["id"])
    create_mcp(client, "af-mcp-2", ws2["id"])

    resp1 = client.get(f"/api/admin/audit?workspace_id={ws1['id']}")
    resp2 = client.get(f"/api/admin/audit?workspace_id={ws2['id']}")
    assert resp1.status_code == 200
    assert resp2.status_code == 200

    for item in resp1.json()["items"]:
        if item["workspace_id"] is not None:
            assert item["workspace_id"] == ws1["id"]
