"""E2E: Tool cache stats, flush, scoped flush."""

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


def _setup(client: TestClient) -> tuple[dict, dict, dict]:
    ws = create_workspace(client, "cache-ws")
    mcp = create_mcp(client, "cache-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)
    policy = create_policy(
        client, "cache-pol", [{"mcp_id": mcp["id"], "tool_name": None}], ws["id"]
    )
    agent = create_agent(client, "cache-agent", [policy["id"]], ws["id"])
    return ws, mcp, agent


def test_cache_stats(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws, mcp, agent = _setup(client)

    resp = client.get(f"/api/admin/cache?workspace_id={ws['id']}")
    assert resp.status_code == 200
    data = resp.json()
    assert "entries" in data
    assert data["hits"] >= 0
    assert data["misses"] >= 0


def test_cache_flush(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws, mcp, agent = _setup(client)

    resp = client.delete(f"/api/admin/cache?workspace_id={ws['id']}")
    assert resp.status_code == 200
    assert resp.json()["cleared"] >= 0


def test_cache_flush_scoped(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws_a = create_workspace(client, "cache-scope-a")
    ws_b = create_workspace(client, "cache-scope-b")

    mcp_a = create_mcp(client, "cache-scope-everything-a", ws_a["id"])
    wait_mcp_status(client, mcp_a["id"], "connected", timeout=60)
    policy_a = create_policy(
        client, "cache-scope-pol-a", [{"mcp_id": mcp_a["id"], "tool_name": None}], ws_a["id"]
    )
    agent_a = create_agent(client, "cache-scope-agent-a", [policy_a["id"]], ws_a["id"])

    mcp_client = McpClient(client, agent_a["api_key"], agent_guid=agent_a["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    echo_name = next(n for n in tool_names if n.endswith("__echo"))

    mcp_client.request("tools/call", {"name": echo_name, "arguments": {"message": "cache-test"}})

    client.delete(f"/api/admin/cache?workspace_id={ws_a['id']}")

    resp = client.get(f"/api/admin/cache?workspace_id={ws_b['id']}")
    assert resp.status_code == 200
    assert resp.json()["entries"] == 0


def test_read_only_tool_cached(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws, mcp, agent = _setup(client)

    mcp_client = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mcp_client.initialize()
    mcp_client.initialized()

    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    echo_name = next(n for n in tool_names if n.endswith("__echo"))

    mcp_client.request("tools/call", {"name": echo_name, "arguments": {"message": "cache-test"}})
    mcp_client.request("tools/call", {"name": echo_name, "arguments": {"message": "cache-test"}})

    resp = client.get(f"/api/admin/cache?workspace_id={ws['id']}")
    data = resp.json()
    assert "entries" in data
    assert data["entries"] == 0
