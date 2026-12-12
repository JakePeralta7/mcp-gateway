"""E2E: RBAC enforcement - granted/denied tools, cross-workspace isolation."""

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


def test_wildcard_permission_grants_all_tools(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "rbac-wild-ws")
    mcp = create_mcp(client, "rbac-wild-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client, "rbac-wild-pol", [{"mcp_id": mcp["id"], "tool_name": None}], ws["id"]
    )
    agent = create_agent(client, "rbac-wild-agent", [policy["id"]], ws["id"])

    mcp_client = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    assert len(tool_names) > 1


def test_cross_workspace_isolation(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws_a = create_workspace(client, "iso-ws-a")
    ws_b = create_workspace(client, "iso-ws-b")

    mcp_a = create_mcp(client, "iso-everything-a", ws_a["id"])
    wait_mcp_status(client, mcp_a["id"], "connected", timeout=60)

    agent_b = create_agent(client, "iso-agent-b", [], ws_b["id"])

    mcp_client = McpClient(client, agent_b["api_key"], agent_guid=agent_b["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    assert len(tool_names) == 0


def test_specific_permission_only_grants_named_tool(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "spec-ws")
    mcp = create_mcp(client, "spec-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client,
        "spec-pol",
        [{"mcp_id": mcp["id"], "tool_name": "echo"}],
        ws["id"],
    )
    agent = create_agent(client, "spec-agent", [policy["id"]], ws["id"])

    mcp_client = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    assert any(n.endswith("__echo") for n in tool_names)
    assert not any(n.endswith("__add") for n in tool_names)

    # Absence from tools/list is not enough: a direct call to the denied
    # namespaced tool must be rejected by the gatekeeper too.
    echo_name = next(n for n in tool_names if n.endswith("__echo"))
    denied_name = echo_name.removesuffix("echo") + "add"
    call_result, _ = mcp_client.request(
        "tools/call",
        {"name": denied_name, "arguments": {"a": 1, "b": 2}},
    )
    assert call_result["result"].get("isError") is True
    assert "tool not allowed" in call_result["result"]["content"][0]["text"]
