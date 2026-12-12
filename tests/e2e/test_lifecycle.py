"""E2E: MCP lifecycle - reconnect a connected MCP and keep using it."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    McpClient,
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_policy,
    create_workspace,
    wait_mcp_status,
)


def test_reconnect_restarts_connected_mcp_and_tools_call_succeeds(
    client: TestClient,
) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "restart-ws")
    mcp = create_mcp(client, "restart-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client, "restart-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    agent = create_agent(client, "restart-agent", [policy["id"]], ws["id"])

    resp = client.post(f"/api/admin/mcps/{mcp['id']}/reconnect")
    assert resp.status_code == 200

    # Reconnect must settle back into a usable connected state — no fixed
    # sleeps, no accepting an intermediate "connecting" status.
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    mcp_client = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    echo_name = next(n for n in tool_names if n.endswith("__echo"))

    result, _ = mcp_client.request(
        "tools/call",
        {"name": echo_name, "arguments": {"message": "after-reconnect"}},
    )
    assert "after-reconnect" in result["result"]["content"][0]["text"]
