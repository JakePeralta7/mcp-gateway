"""E2E: Agent-facing /mcp endpoint - full MCP protocol flow."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    McpClient,
    create_agent,
    create_mcp,
    create_policy,
    create_workspace,
    wait_mcp_status,
)


def _setup(client: TestClient, *, tool_name: str | None = "echo") -> tuple[dict, str]:
    """Bootstrap, create workspace+MCP+policy+agent, return (agent, api_key)."""
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)
    ws = create_workspace(client, "e2e-ws")
    mcp = create_mcp(client, "e2e-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    perms = [{"mcp_id": mcp["id"], "tool_name": tool_name}]
    policy = create_policy(client, "e2e-pol", perms, ws["id"])
    agent = create_agent(client, "e2e-agent", [policy["id"]], ws["id"])
    return agent, agent["api_key"]


def _setup_search(client: TestClient, *, tool_name: str | None = "echo") -> tuple[dict, str]:
    """Like _setup but with an agent in tool-search exposure mode."""
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)
    ws = create_workspace(client, "e2e-search-ws")
    mcp = create_mcp(client, "e2e-search-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    perms = [{"mcp_id": mcp["id"], "tool_name": tool_name}]
    policy = create_policy(client, "e2e-search-pol", perms, ws["id"])
    agent = create_agent(
        client, "e2e-search-agent", [policy["id"]], ws["id"], tool_exposure_mode="search"
    )
    return agent, agent["api_key"]


def test_initialize_and_tools_list(client: TestClient) -> None:
    agent, api_key = _setup(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])

    result = mcp.initialize()
    assert "result" in result

    mcp.initialized()

    result, status = mcp.request("tools/list", {})
    assert status in (200, 202)
    tool_names = [t["name"] for t in result["result"]["tools"]]
    assert any(n.endswith("__echo") for n in tool_names)


def test_tools_call_granted(client: TestClient) -> None:
    agent, api_key = _setup(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    echo_name = next(n for n in tool_names if n.endswith("__echo"))

    result, _ = mcp.request(
        "tools/call",
        {"name": echo_name, "arguments": {"message": "hello"}},
    )
    content = result["result"]["content"]
    assert len(content) > 0
    assert "hello" in content[0]["text"]


def test_tools_call_denied(client: TestClient) -> None:
    agent, api_key = _setup(client, tool_name="echo")
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request(
        "tools/call",
        {"name": "add", "arguments": {"a": 1, "b": 2}},
    )
    assert result["result"].get("isError") is True


def test_search_mode_tools_list_is_synthetic(client: TestClient) -> None:
    import json

    agent, api_key = _setup_search(client)
    assert agent["tool_exposure_mode"] == "search"

    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request("tools/list", {})
    names = [t["name"] for t in result["result"]["tools"]]
    assert names == ["gateway__search_tools", "gateway__call_tool"], names

    call_result, _ = mcp.request(
        "tools/call",
        {
            "name": "gateway__search_tools",
            "arguments": {"query": "echo this message back"},
        },
    )
    assert not call_result["result"].get("isError")
    definitions = json.loads(call_result["result"]["content"][0]["text"])
    echo_names = [d["name"] for d in definitions if d["name"].endswith("__echo")]
    assert any(n.startswith("e2e-search-ws__e2e-search-everything__") for n in echo_names)


def test_search_discovery_then_direct_and_proxy_call(client: TestClient) -> None:
    import json

    agent, api_key = _setup_search(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    search_result, _ = mcp.request(
        "tools/call",
        {"name": "gateway__search_tools", "arguments": {"query": "echo"}},
    )
    definitions = json.loads(search_result["result"]["content"][0]["text"])
    echo_def = next(d for d in definitions if d["name"].endswith("__echo"))

    direct_result, _ = mcp.request(
        "tools/call",
        {"name": echo_def["name"], "arguments": {"message": "direct"}},
    )
    assert "direct" in direct_result["result"]["content"][0]["text"]

    proxy_result, _ = mcp.request(
        "tools/call",
        {
            "name": "gateway__call_tool",
            "arguments": {"name": echo_def["name"], "arguments": {"message": "proxied"}},
        },
    )
    assert "proxied" in proxy_result["result"]["content"][0]["text"]


def test_search_mode_still_enforces_rbac(client: TestClient) -> None:
    agent, api_key = _setup_search(client, tool_name="echo")
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request("tools/call", {"name": "add", "arguments": {"a": 1, "b": 2}})
    assert result["result"].get("isError") is True


def test_bearer_auth_required(client: TestClient) -> None:
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)
    ws = create_workspace(client, "auth-ws")
    mcp = create_mcp(client, "auth-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client, "auth-pol", [{"mcp_id": mcp["id"], "tool_name": None}], ws["id"]
    )
    agent = create_agent(client, "auth-agent", [policy["id"]], ws["id"])

    resp = client.post(
        f"/mcp/{agent['guid']}",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1.0"},
            },
        },
    )
    assert resp.status_code == 401


def test_disabled_agent_rejected(client: TestClient) -> None:
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)
    ws = create_workspace(client, "dis-ws")
    mcp = create_mcp(client, "dis-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client, "dis-pol", [{"mcp_id": mcp["id"], "tool_name": None}], ws["id"]
    )
    agent = create_agent(client, "dis-agent", [policy["id"]], ws["id"])

    client.put(
        f"/api/admin/agents/{agent['id']}",
        json={"name": "dis-agent", "workspace_id": ws["id"], "enabled": False},
    )

    mcp_client = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    resp = client.post(
        f"/mcp/{agent['guid']}",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1.0"},
            },
        },
        headers=mcp_client._headers(),
    )
    assert resp.status_code == 401
