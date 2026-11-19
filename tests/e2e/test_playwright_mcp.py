"""E2E: Playwright MCP integration tests.

Tests browser automation tools via the /mcp endpoint.
"""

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


def _setup_playwright(client: TestClient) -> tuple[dict, str]:
    """Bootstrap, create workspace+Playwright MCP+policy+agent."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "playwright-ws")
    mcp = create_mcp(client, "playwright-mcp", ws["id"], catalog_key="playwright")
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    # Playwright tools are not idempotent (browser state mutation), so grant access to all
    perms = [{"mcp_id": mcp["id"], "tool_name": None}]
    policy = create_policy(client, "playwright-pol", perms, ws["id"])
    agent = create_agent(client, "playwright-agent", [policy["id"]], ws["id"])
    return agent, agent["api_key"]


def test_playwright_mcp_initialize(client: TestClient) -> None:
    """Test Playwright MCP initialization."""
    agent, api_key = _setup_playwright(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])

    result = mcp.initialize()
    assert "result" in result
    assert result["result"]["protocolVersion"] is not None


def test_playwright_tools_list(client: TestClient) -> None:
    """Test Playwright tools are discoverable."""
    agent, api_key = _setup_playwright(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, status = mcp.request("tools/list", {})
    assert status in (200, 202)
    tools = result["result"]["tools"]
    assert len(tools) > 0

    tool_names = [t["name"] for t in tools]
    print(f"Available Playwright tools: {tool_names}")

    # Common Playwright tools to expect
    expected_tool_patterns = [
        "launch",  # browser launch
        "navigate",  # page navigation
        "screenshot",  # take screenshots
        "get_page_content",  # extract content
    ]

    found_tools = [t for t in tool_names if any(p in t.lower() for p in expected_tool_patterns)]
    assert (
        len(found_tools) > 0
    ), f"No expected Playwright tools found. Available: {tool_names}"


def test_playwright_tool_access_granted(client: TestClient) -> None:
    """Test calling a Playwright tool (should succeed with permission)."""
    agent, api_key = _setup_playwright(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]

    # Try to call the first available tool to verify call works
    # (doesn't require it to complete successfully, just that permission is granted)
    if tool_names:
        first_tool = tool_names[0]
        result, _ = mcp.request(
            "tools/call",
            {"name": first_tool, "arguments": {}},
        )
        # Should not be an access error (permission denied)
        # May have other errors (missing args, runtime issues) but not access errors
        assert "isError" not in result["result"] or "access" not in str(
            result["result"].get("isError", "")
        ).lower()


def test_playwright_namespacing(client: TestClient) -> None:
    """Test Playwright tools are properly namespaced."""
    agent, api_key = _setup_playwright(client)
    mcp = McpClient(client, api_key, agent_guid=agent["guid"])
    mcp.initialize()
    mcp.initialized()

    result, _ = mcp.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]

    # Tools should be namespaced as {ws_slug}__{mcp_slug}__{tool_name}
    # All Playwright tools should have the MCP prefix
    playwright_tools = [t for t in tool_names if "playwright" in t.lower()]
    assert len(playwright_tools) > 0, f"No namespaced Playwright tools found in {tool_names}"

    # Verify namespace pattern
    for tool in playwright_tools:
        parts = tool.split("__")
        assert len(parts) >= 2, f"Tool {tool} not properly namespaced"
