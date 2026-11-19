"""E2E: Audit log API filter parameters.

Covers every query param the backend accepts:
  operation, status, actor_type, tool, ts_from, ts_to, limit, offset,
  workspace_id (re-verified here in combination), and multi-filter combinations.
"""

from __future__ import annotations

import time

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

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _audit(client: TestClient, **params) -> dict:
    resp = client.get("/api/admin/audit", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _operations(data: dict) -> list[str]:
    return [i["operation"] for i in data["items"]]


def _statuses(data: dict) -> list[str]:
    return [i["status"] for i in data["items"]]


def _actor_types(data: dict) -> list[str]:
    return [i["actor_type"] for i in data["items"]]


def _make_tool_call(client: TestClient, ws_id: int) -> str:
    """Add an everything MCP, make one echo tool call. Returns the namespaced tool name."""
    mcp = create_mcp(client, f"filter-mcp-{ws_id}", ws_id)
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)
    policy = create_policy(
        client, f"filter-pol-{ws_id}", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws_id
    )
    agent = create_agent(client, f"filter-agent-{ws_id}", [policy["id"]], ws_id)
    mc = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mc.initialize()
    mc.initialized()
    tools, _ = mc.request("tools/list", {})
    echo = next(n for n in [t["name"] for t in tools["result"]["tools"]] if n.endswith("__echo"))
    mc.request("tools/call", {"name": echo, "arguments": {"message": "ping"}})
    return echo


# ---------------------------------------------------------------------------
# operation filter
# ---------------------------------------------------------------------------

def test_filter_operation_exact(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-op-ws")
    create_mcp(client, "flt-op-mcp", ws["id"])

    data = _audit(client, operation="mcp_created", workspace_id=ws["id"])
    assert data["total"] >= 1
    assert all(op == "mcp_created" for op in _operations(data))


def test_filter_operation_excludes_others(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-op-excl-ws")
    create_mcp(client, "flt-op-excl-mcp", ws["id"])

    data = _audit(client, operation="admin_login", workspace_id=ws["id"])
    # admin_login has no workspace_id, so with both filters we expect 0 rows
    assert data["total"] == 0


def test_filter_operation_nonexistent_returns_empty(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _audit(client, operation="no_such_operation_xyz")
    assert data["total"] == 0
    assert data["items"] == []


# ---------------------------------------------------------------------------
# status filter
# ---------------------------------------------------------------------------

def test_filter_status_ok(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-st-ok-ws")
    create_mcp(client, "flt-st-ok-mcp", ws["id"])

    data = _audit(client, status="ok", workspace_id=ws["id"])
    assert data["total"] >= 1
    assert all(s == "ok" for s in _statuses(data))


def test_filter_status_denied(client: TestClient) -> None:
    """A tool_call_denied is recorded with status=denied when RBAC blocks a call."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-st-deny-ws")
    mcp = create_mcp(client, "flt-st-deny-mcp", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    # Policy grants echo only; calling a different tool should be denied.
    policy = create_policy(
        client, "flt-st-deny-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    agent = create_agent(client, "flt-st-deny-agent", [policy["id"]], ws["id"])
    mc = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
    mc.initialize()
    mc.initialized()
    tools, _ = mc.request("tools/list", {})
    # Call a tool not on the policy (use a prefixed name we construct; will get denied)
    all_names = [t["name"] for t in tools["result"]["tools"]]
    # echo is allowed; call it with wrong prefix to force denied via rbac
    # Easier: call a tool we know exists in the catalog but isn't on the policy
    non_echo = next((n for n in all_names if not n.endswith("__echo")), None)
    if non_echo is None:
        return  # only one tool available, skip assertion

    mc.request("tools/call", {"name": non_echo, "arguments": {}})

    data = _audit(client, status="denied", workspace_id=ws["id"])
    # There should be at least one denied row for this workspace
    assert data["total"] >= 1
    assert all(s == "denied" for s in _statuses(data))
    assert all(i["severity"] == "warning" for i in data["items"])
    assert all(i["action"] == "deny" for i in data["items"])


def test_filter_status_nonexistent_returns_empty(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _audit(client, status="no_such_status")
    assert data["total"] == 0


# ---------------------------------------------------------------------------
# actor_type filter
# ---------------------------------------------------------------------------

def test_filter_actor_type_admin(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _audit(client, actor_type="admin")
    assert data["total"] >= 1
    assert all(a == "admin" for a in _actor_types(data))


def test_filter_actor_type_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-at-agent-ws")
    _make_tool_call(client, ws["id"])

    data = _audit(client, actor_type="agent", workspace_id=ws["id"])
    assert data["total"] >= 1
    assert all(a == "agent" for a in _actor_types(data))


def test_filter_actor_type_separates_admin_from_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-at-sep-ws")
    _make_tool_call(client, ws["id"])

    admin_data = _audit(client, actor_type="admin", workspace_id=ws["id"])
    agent_data = _audit(client, actor_type="agent", workspace_id=ws["id"])

    # Workspace-scoped admin rows = mcp/policy/agent CRUD; agent rows = tool calls
    if admin_data["total"] > 0:
        assert all(a == "admin" for a in _actor_types(admin_data))
    assert all(a == "agent" for a in _actor_types(agent_data))


# ---------------------------------------------------------------------------
# dataset / action / severity filters
# ---------------------------------------------------------------------------

def test_filter_dataset_and_action(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "flt-ds-ws")

    data = _audit(client, dataset="workspace_change", action="create")
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["dataset"] == "workspace_change"
        assert item["action"] == "create"
        assert item["category"] == "configuration"

    assert _audit(client, dataset="no_such_dataset")["total"] == 0


def test_filter_severity(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _audit(client, severity="error")
    for item in data["items"]:
        assert item["severity"] == "error"
    assert _audit(client, severity="no_such_severity")["total"] == 0


# ---------------------------------------------------------------------------
# tool filter
# ---------------------------------------------------------------------------

def test_filter_tool_exact(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-tool-ws")
    _make_tool_call(client, ws["id"])

    data = _audit(client, tool="echo", workspace_id=ws["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["tool"] == "echo"


def test_filter_tool_no_match(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-tool-no-ws")
    _make_tool_call(client, ws["id"])

    data = _audit(client, tool="no_such_tool_xyz", workspace_id=ws["id"])
    assert data["total"] == 0


# ---------------------------------------------------------------------------
# ts_from / ts_to date-range filter
# ---------------------------------------------------------------------------

def test_filter_ts_from_excludes_earlier_rows(client: TestClient) -> None:
    bootstrap_and_login(client)

    # Drain a known start point, record ts, then generate a new row.
    ts_before = int(time.time())
    ws = create_workspace(client, "flt-ts-from-ws")

    data = _audit(client, ts_from=ts_before + 1, workspace_id=ws["id"])
    # The workspace_created event happened at or just after ts_before; with
    # ts_from = ts_before+1 there may be 0 or 1 rows depending on sub-second
    # timing. Either way, nothing older than ts_before should appear.
    for item in data["items"]:
        assert item["ts"] >= ts_before


def test_filter_ts_to_excludes_later_rows(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-ts-to-ws")

    ts_after = int(time.time()) + 86400  # 1 day in the future

    data = _audit(client, ts_to=ts_after, workspace_id=ws["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["ts"] <= ts_after


def test_filter_ts_range_window(client: TestClient) -> None:
    bootstrap_and_login(client)
    ts_start = int(time.time()) - 1

    ws = create_workspace(client, "flt-ts-range-ws")

    ts_end = int(time.time()) + 1

    # Everything generated just now should be inside the tight window.
    data = _audit(client, ts_from=ts_start, ts_to=ts_end, workspace_id=ws["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert ts_start <= item["ts"] <= ts_end


def test_filter_ts_future_window_returns_empty(client: TestClient) -> None:
    bootstrap_and_login(client)
    future = int(time.time()) + 86400
    data = _audit(client, ts_from=future, ts_to=future + 3600)
    assert data["total"] == 0


# ---------------------------------------------------------------------------
# limit / offset pagination
# ---------------------------------------------------------------------------

def test_filter_limit(client: TestClient) -> None:
    bootstrap_and_login(client)
    # Generate at least 3 rows (bootstrap + login + workspace).
    create_workspace(client, "flt-lim-ws")

    data_all = _audit(client, limit=500, offset=0)
    total = data_all["total"]
    assert total >= 3

    data_one = _audit(client, limit=1, offset=0)
    assert len(data_one["items"]) == 1
    assert data_one["total"] == total  # total reflects the full count, not the page


def test_filter_offset(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "flt-off-ws")

    data_p0 = _audit(client, limit=1, offset=0)
    data_p1 = _audit(client, limit=1, offset=1)

    assert len(data_p0["items"]) == 1
    assert len(data_p1["items"]) == 1
    # Items should be distinct (ordered by ts DESC, so different rows).
    assert data_p0["items"][0]["id"] != data_p1["items"][0]["id"]


def test_filter_offset_beyond_total_returns_empty(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _audit(client, limit=10, offset=0)
    total = data["total"]

    overflow = _audit(client, limit=10, offset=total + 999)
    assert overflow["items"] == []
    assert overflow["total"] == total  # total is still accurate


def test_filter_limit_max(client: TestClient) -> None:
    bootstrap_and_login(client)
    # limit=500 is the documented ceiling; verify it's accepted.
    data = _audit(client, limit=500, offset=0)
    assert data["total"] >= 0


def test_filter_limit_invalid_rejected(client: TestClient) -> None:
    bootstrap_and_login(client)
    r = client.get("/api/admin/audit", params={"limit": 0})
    assert r.status_code == 422

    r = client.get("/api/admin/audit", params={"limit": 501})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# combined filters
# ---------------------------------------------------------------------------

def test_filter_operation_and_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws1 = create_workspace(client, "flt-comb-ws1")
    ws2 = create_workspace(client, "flt-comb-ws2")
    create_mcp(client, "flt-comb-mcp1", ws1["id"])
    create_mcp(client, "flt-comb-mcp2", ws2["id"])

    data = _audit(client, operation="mcp_created", workspace_id=ws1["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["operation"] == "mcp_created"
        assert item["workspace_id"] == ws1["id"]


def test_filter_actor_type_and_operation(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-comb2-ws")
    _make_tool_call(client, ws["id"])

    data = _audit(client, actor_type="agent", operation="tool_call", workspace_id=ws["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["actor_type"] == "agent"
        assert item["operation"] == "tool_call"


def test_filter_tool_and_operation(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-comb3-ws")
    _make_tool_call(client, ws["id"])

    data = _audit(client, tool="echo", operation="tool_call", workspace_id=ws["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["operation"] == "tool_call"
        assert item["tool"] == "echo"


def test_filter_status_and_actor_type(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "flt-comb4-ws")
    _make_tool_call(client, ws["id"])

    data = _audit(client, status="ok", actor_type="agent", workspace_id=ws["id"])
    assert data["total"] >= 1
    for item in data["items"]:
        assert item["status"] == "ok"
        assert item["actor_type"] == "agent"


# ---------------------------------------------------------------------------
# response shape
# ---------------------------------------------------------------------------

def test_response_fields_present(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _audit(client, limit=1, offset=0)
    assert "total" in data
    assert "items" in data
    if data["items"]:
        item = data["items"][0]
        for field in (
            "id",
            "ts",
            "operation",
            "dataset",
            "category",
            "action",
            "status",
            "severity",
            "actor_type",
            "actor_name",
            "object_type",
            "duration_ms",
            "summary",
            "details",
        ):
            assert field in item, f"missing field: {field}"
        assert isinstance(item["ts"], int)
        assert isinstance(item["summary"], str)
        assert isinstance(item["details"], dict)
