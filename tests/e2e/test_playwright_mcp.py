"""E2E: Playwright MCP upstream surface loads through the gateway.

Requires the external ``mcp/playwright:latest`` image and a working upstream
browser MCP surface, so it runs only in the scheduled ``e2e-full`` lane (marked
slow and registered in docs/development/suite-health.json) rather than the
on-demand PR gating matrix.
"""

from __future__ import annotations

import pytest


@pytest.mark.slow
def test_playwright_tools_list_is_namespaced(make_agent_stack) -> None:
    """Playwright's tools surface via /mcp namespaced; fails on upstream discovery regressions."""
    # Playwright tools mutate browser state, so grant all tools (None).
    stack = make_agent_stack(
        catalog_key="playwright",
        ws_name="playwright-ws",
        mcp_name="playwright-mcp",
        agent_name="playwright-agent",
        policy_name="playwright-pol",
        tool=None,
    )
    mcp = stack["mcp_client"]
    mcp.initialize()
    mcp.initialized()

    result, status = mcp.request("tools/list", {})
    assert status in (200, 202)
    tool_names = [t["name"] for t in result["result"]["tools"]]
    assert tool_names, "no tools surfaced from the Playwright MCP"

    # Namespaced as {ws_slug}__{mcp_slug}__{tool_name}.
    assert any(n.startswith("playwright-ws__playwright-mcp__") for n in tool_names), tool_names

    # The upstream surface actually loaded (browser automation tools).
    expected_tool_patterns = ["launch", "navigate", "screenshot", "get_page_content"]
    found_tools = [t for t in tool_names if any(p in t.lower() for p in expected_tool_patterns)]
    assert found_tools, f"No expected Playwright tools found. Available: {tool_names}"
