"""E2E: Agent-facing /mcp endpoint - full MCP protocol flow."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    McpClient,
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_policy,
    create_workspace,
)


def _initialize_payload() -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": McpClient.PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1.0"},
        },
    }


def test_initialize_and_tools_list(make_agent_stack) -> None:
    mcp = make_agent_stack()["mcp_client"]

    result = mcp.initialize()
    assert "result" in result

    mcp.initialized()

    result, status = mcp.request("tools/list", {})
    assert status in (200, 202)
    tool_names = [t["name"] for t in result["result"]["tools"]]
    assert any(n.endswith("__echo") for n in tool_names)


def test_tools_call_granted(make_agent_stack) -> None:
    mcp = make_agent_stack()["mcp_client"]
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


@pytest.mark.parametrize("exposure_mode", [None, "search"], ids=["direct", "search"])
def test_denied_namespaced_tool_call_rejected(make_agent_stack, exposure_mode) -> None:
    """RBAC denial must trigger on the real namespaced tool, in both modes.

    The policy grants only ``echo``. tools/list and search are RBAC-filtered,
    so they never advertise the denied ``add`` tool; derive its namespaced
    name from the granted echo name's namespace prefix instead. The name is
    a real upstream tool (``add`` exists in the everything MCP and gets
    valid arguments below), so with RBAC broken the call would succeed — a
    bare ``add`` would be rejected as unknown even then. The granted echo
    call in the same test is the positive control.
    """
    mcp = make_agent_stack(exposure_mode=exposure_mode)["mcp_client"]
    mcp.initialize()
    mcp.initialized()

    if exposure_mode == "search":
        granted = mcp.request(
            "tools/call",
            {"name": "gateway__search_tools", "arguments": {"query": "echo"}},
        )[0]
        definitions = json.loads(granted["result"]["content"][0]["text"])
        granted_name = next(d["name"] for d in definitions if d["name"].endswith("__echo"))
    else:
        result, _ = mcp.request("tools/list", {})
        tool_names = [t["name"] for t in result["result"]["tools"]]
        granted_name = next(n for n in tool_names if n.endswith("__echo"))

    denied_name = granted_name.rsplit("__", 1)[0] + "__add"

    granted_result, _ = mcp.request(
        "tools/call",
        {"name": granted_name, "arguments": {"message": "hello"}},
    )
    assert "hello" in granted_result["result"]["content"][0]["text"]

    denied_result, _ = mcp.request(
        "tools/call",
        {"name": denied_name, "arguments": {"a": 1, "b": 2}},
    )
    assert denied_result["result"].get("isError") is True


def test_search_mode_tools_list_is_synthetic(make_agent_stack) -> None:
    stack = make_agent_stack(exposure_mode="search")
    assert stack["agent"]["tool_exposure_mode"] == "search"

    mcp = stack["mcp_client"]
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request("tools/list", {})
    names = [t["name"] for t in result["result"]["tools"]]
    assert sorted(names) == ["gateway__call_tool", "gateway__search_tools"], names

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
    assert any(n.startswith("e2e-ws__e2e-everything__") for n in echo_names)


def test_search_discovery_then_direct_and_proxy_call(make_agent_stack) -> None:
    mcp = make_agent_stack(exposure_mode="search")["mcp_client"]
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


def _setup_never_started_agent(client: TestClient, prefix: str) -> dict:
    """Workspace + disabled MCP (never started) + agent, no container wait.

    The middleware rejects unauthenticated/disabled agents before any MCP
    session exists, so these tests must not pay for a container start.
    """
    bootstrap_and_login(client)
    ws = create_workspace(client, f"{prefix}-ws")
    mcp = create_mcp(client, f"{prefix}-everything", ws["id"], enabled=False)
    policy = create_policy(
        client, f"{prefix}-pol", [{"mcp_id": mcp["id"], "tool_name": None}], ws["id"]
    )
    return create_agent(client, f"{prefix}-agent", [policy["id"]], ws["id"])


def test_bearer_auth_required(client: TestClient) -> None:
    agent = _setup_never_started_agent(client, "auth")
    mcp = McpClient(client, agent["api_key"], agent_guid=agent["guid"])

    resp = mcp.post_raw(_initialize_payload())
    assert resp.status_code == 401


def test_disabled_agent_rejected(client: TestClient) -> None:
    agent = _setup_never_started_agent(client, "dis")
    ws_id = agent["workspace_id"]

    client.put(
        f"/api/admin/agents/{agent['id']}",
        json={"name": "dis-agent", "workspace_id": ws_id, "enabled": False},
    )

    mcp = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    resp = mcp.post_raw(
        _initialize_payload(),
        headers={
            "Authorization": f"Bearer {agent['api_key']}",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert resp.status_code == 401
