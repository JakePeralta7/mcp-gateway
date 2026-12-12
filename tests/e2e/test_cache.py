"""E2E: tool cache — readOnlyHint tools are cached; flush is workspace-scoped.

The fetch catalog declares a default ``readOnlyHint: true``, so its tools are
cacheable (the everything MCP declares no hints and is never cached — that
gate is covered service-free by ``test_cacheable_only_readonly_hint``;
idempotentHint-only tools are likewise never cached). Fetching
example.com needs container internet egress, acceptable in this lane.
"""

from __future__ import annotations


def _fetch_once(stack: dict) -> None:
    mcp_client = stack["mcp_client"]
    mcp_client.initialize()
    mcp_client.initialized()
    result, _ = mcp_client.request("tools/list", {})
    tool_names = [t["name"] for t in result["result"]["tools"]]
    fetch_name = next(n for n in tool_names if n.endswith("__fetch"))
    mcp_client.request(
        "tools/call",
        {"name": fetch_name, "arguments": {"url": "https://example.com"}},
    )


def _entries(client, workspace_id: int) -> int:
    resp = client.get(f"/api/admin/cache?workspace_id={workspace_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()["entries"]


def test_cache_populated_and_flush_is_workspace_scoped(make_agent_stack) -> None:
    stack_a = make_agent_stack(
        catalog_key="fetch",
        ws_name="cache-a",
        mcp_name="cache-fetch-a",
        agent_name="cache-agent-a",
        policy_name="cache-pol-a",
        tool=None,
    )
    stack_b = make_agent_stack(
        catalog_key="fetch",
        ws_name="cache-b",
        mcp_name="cache-fetch-b",
        agent_name="cache-agent-b",
        policy_name="cache-pol-b",
        tool=None,
    )
    client = stack_a["client"]
    _fetch_once(stack_a)
    _fetch_once(stack_b)

    entries_a = _entries(client, stack_a["workspace"]["id"])
    entries_b = _entries(client, stack_b["workspace"]["id"])
    assert entries_a >= 1, "readOnlyHint fetch call was not cached in ws-a"
    assert entries_b >= 1, "readOnlyHint fetch call was not cached in ws-b"

    flushed = client.delete(f"/api/admin/cache?workspace_id={stack_a['workspace']['id']}")
    assert flushed.status_code == 200, flushed.text

    assert _entries(client, stack_a["workspace"]["id"]) == 0
    assert _entries(client, stack_b["workspace"]["id"]) == entries_b
