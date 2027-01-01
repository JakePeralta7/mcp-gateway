"""E2E: Audit log API filter parameters over one shared seed dataset.

A single module-scoped seed (one workspace, one everything MCP, one allowed
echo call, one denied call, one failing call, plus the bootstrap admin
actions) backs every filter case, so the Docker MCP is spawned once for the
module instead of once per test. Queries are scoped by ``workspace_id``
wherever the API allows it, which keeps totals free of cross-test races.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import NullPool

from app.db.session import configure_engine
from app.main import create_app
from app.mcps.runtime import DockerContainerRuntime
from tests.e2e.conftest import (
    _TEST_DB_URL,
    McpClient,
    _clickhouse_target,
    _reset_clickhouse,
    _reset_db,
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_policy,
    create_workspace,
    install_csrf_hook,
    wait_mcp_status,
)


def _audit(client: TestClient, **params) -> dict:
    resp = client.get("/api/admin/audit", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _insert_ch_row(
    workspace_id: int,
    ts_epoch: int,
    *,
    status: str = "ok",
    severity: str = "info",
    row_id: str | None = None,
) -> str:
    """Insert one audit row directly in ClickHouse with an explicit ts."""
    import clickhouse_connect

    row_id = row_id or str(uuid4())
    host, port, database = _clickhouse_target()
    ch = clickhouse_connect.get_client(host=host, port=port, database=database)
    columns = [
        "id",
        "ts",
        "workspace_id",
        "actor_type",
        "actor_id",
        "actor_name",
        "operation",
        "dataset",
        "category",
        "action",
        "status",
        "severity",
        "reason",
        "details",
        "mcp_id",
        "mcp_name",
        "tool",
        "object_type",
        "object_id",
        "object_name",
        "duration_ms",
        "ip",
        "user_agent",
    ]
    values = [
        row_id,
        datetime.fromtimestamp(ts_epoch, tz=UTC),
        workspace_id,
        "agent",
        "seed-agent",
        "seed",
        "tool_call",
        "tool_activity",
        "tool",
        "call",
        status,
        severity,
        None,
        "{}",
        None,
        None,
        "echo",
        "tool",
        "echo",
        "echo",
        1,
        None,
        None,
    ]
    try:
        ch.insert("audit_logs", [values], column_names=columns)
    finally:
        ch.close()
    return row_id


@pytest.fixture(scope="module")
def seeded():
    """Seed one workspace/MCP/agent once for the whole module.

    ``fresh_db``/``client`` are function-scoped (Postgres + ClickHouse are
    reset per test), so a module seed cannot depend on them; this fixture
    performs the same configure + reset once and owns one app/client for the
    module. Seed names carry a uuid suffix so a re-run against a retained
    database cannot collide.
    """
    configure_engine(_TEST_DB_URL, poolclass=NullPool)
    asyncio.run(_reset_db())
    asyncio.run(_reset_clickhouse())
    suffix = uuid4().hex[:8]
    app = create_app(container_runtime=DockerContainerRuntime())
    with TestClient(app) as client:
        install_csrf_hook(client)
        bootstrap_and_login(client)
        ws = create_workspace(client, f"flt-{suffix}-ws")
        mcp = create_mcp(client, f"flt-{suffix}-mcp", ws["id"])
        wait_mcp_status(client, mcp["id"], "connected", timeout=60)
        policy = create_policy(
            client,
            f"flt-{suffix}-pol",
            [{"mcp_id": mcp["id"], "tool_name": "echo"}],
            ws["id"],
        )
        agent = create_agent(client, f"flt-{suffix}-agent", [policy["id"]], ws["id"])
        mc = McpClient(client, agent["api_key"], agent_guid=agent["guid"])
        mc.initialize()
        mc.initialized()
        tools, _ = mc.request("tools/list", {})
        names = [t["name"] for t in tools["result"]["tools"]]
        echo = next(n for n in names if n.endswith("__echo"))
        mc.request("tools/call", {"name": echo, "arguments": {"message": "ping"}})
        # Policy grants echo only, so tools/list only shows echo; construct
        # the denied namespaced name from the slugs (add exists upstream in
        # the everything MCP but is not granted to this agent).
        denied = f"flt-{suffix}-ws__flt-{suffix}-mcp__add"
        mc.request("tools/call", {"name": denied, "arguments": {}})
        # Missing the required echo argument: an upstream validation error,
        # recorded with status=error / severity=error when the MCP surfaces it.
        mc.request("tools/call", {"name": echo, "arguments": {}})
        if _audit(client, severity="error", workspace_id=ws["id"])["total"] == 0:
            # The upstream server accepted the malformed call; seed the
            # error-severity row directly so the severity filter case below
            # stays deterministic instead of depending on upstream validation.
            _insert_ch_row(ws["id"], int(time.time()), status="error", severity="error")
        yield SimpleNamespace(client=client, workspace_id=ws["id"], suffix=suffix)


@pytest.mark.parametrize(
    ("extra_params", "field_checks"),
    [
        pytest.param(
            {"operation": "mcp_created"},
            {"operation": "mcp_created"},
            id="operation",
        ),
        pytest.param({"status": "ok"}, {"status": "ok"}, id="status-ok"),
        pytest.param(
            {"status": "denied"},
            {"status": "denied", "severity": "warning", "action": "deny"},
            id="status-denied",
        ),
        pytest.param({"actor_type": "admin"}, {"actor_type": "admin"}, id="actor-admin"),
        pytest.param({"actor_type": "agent"}, {"actor_type": "agent"}, id="actor-agent"),
        pytest.param(
            {"dataset": "workspace_change", "action": "create"},
            {
                "dataset": "workspace_change",
                "action": "create",
                "category": "configuration",
            },
            id="dataset-and-action",
        ),
        pytest.param(
            {"category": "configuration"},
            {"category": "configuration"},
            id="category-configuration",
        ),
        pytest.param({"tool": "echo"}, {"tool": "echo"}, id="tool-exact"),
        pytest.param(
            {"tool": "echo", "operation": "tool_call"},
            {"tool": "echo", "operation": "tool_call"},
            id="tool-and-operation",
        ),
        pytest.param(
            {"actor_type": "agent", "operation": "tool_call"},
            {"actor_type": "agent", "operation": "tool_call"},
            id="actor-and-operation",
        ),
        pytest.param(
            {"status": "ok", "actor_type": "agent"},
            {"status": "ok", "actor_type": "agent"},
            id="status-and-actor",
        ),
        pytest.param({"severity": "error"}, {"severity": "error"}, id="severity-error"),
    ],
)
def test_filter_matches_seeded_rows(seeded, extra_params, field_checks) -> None:
    data = _audit(
        seeded.client,
        **extra_params,
        workspace_id=seeded.workspace_id,
        limit=500,
    )
    assert data["total"] >= 1, extra_params
    for item in data["items"]:
        for field, expected in field_checks.items():
            assert item[field] == expected


@pytest.mark.parametrize(
    "extra_params",
    [
        pytest.param({"status": "no_such_status"}, id="unknown-status"),
        pytest.param({"dataset": "no_such_dataset"}, id="unknown-dataset"),
        pytest.param({"severity": "no_such_severity"}, id="unknown-severity"),
        pytest.param({"category": "no-such-category"}, id="unknown-category"),
        pytest.param({"operation": "no_such_operation_xyz"}, id="unknown-operation"),
        pytest.param({"tool": "no_such_tool_xyz"}, id="unknown-tool"),
    ],
)
def test_filter_unknown_values_return_empty(seeded, extra_params) -> None:
    data = _audit(seeded.client, **extra_params, workspace_id=seeded.workspace_id)
    assert data["total"] == 0
    assert data["items"] == []


def test_filter_workspace_scope_isolates_rows(seeded) -> None:
    client = seeded.client
    other = create_workspace(client, f"flt-{seeded.suffix}-other-ws")

    seeded_data = _audit(client, operation="mcp_created", workspace_id=seeded.workspace_id)
    assert seeded_data["total"] >= 1
    assert all(item["workspace_id"] == seeded.workspace_id for item in seeded_data["items"])

    # The other workspace has no MCP, so the same operation is empty there,
    # while its own workspace_created row is scoped to it alone.
    assert _audit(client, operation="mcp_created", workspace_id=other["id"])["total"] == 0
    other_data = _audit(client, workspace_id=other["id"])
    assert other_data["total"] >= 1
    assert all(item["workspace_id"] == other["id"] for item in other_data["items"])


def test_filter_timestamps_with_inserted_rows(seeded) -> None:
    # Deterministic windows over directly inserted old/new ClickHouse rows.
    # Anchor within the audit TTL (90 days) so the table does not drop them.
    base = int(time.time()) - 7200
    old_id = _insert_ch_row(seeded.workspace_id, base)
    new_id = _insert_ch_row(seeded.workspace_id, base + 3600)

    def _window_ids(**params) -> set[str]:
        data = _audit(seeded.client, workspace_id=seeded.workspace_id, limit=500, **params)
        return {item["id"] for item in data["items"]}

    # ClickHouse inserts can lag visibility briefly; poll the wide window.
    deadline = time.time() + 10
    while time.time() < deadline:
        if {old_id, new_id} <= _window_ids(ts_from=base - 10, ts_to=base + 3610):
            break
        time.sleep(0.25)
    else:
        raise AssertionError("inserted audit rows never became visible through the API")

    from_ids = _window_ids(ts_from=base + 1800)
    assert new_id in from_ids
    assert old_id not in from_ids

    to_ids = _window_ids(ts_to=base + 1800)
    assert old_id in to_ids
    assert new_id not in to_ids

    range_ids = _window_ids(ts_from=base - 10, ts_to=base + 3610)
    assert {old_id, new_id} <= range_ids

    future = int(time.time()) + 86400
    assert _window_ids(ts_from=future, ts_to=future + 3600) == set()


def test_pagination_workspace_scoped(seeded) -> None:
    client = seeded.client
    ws_id = seeded.workspace_id

    data_all = _audit(client, workspace_id=ws_id, limit=500, offset=0)
    total = data_all["total"]
    assert total >= 3

    data_one = _audit(client, workspace_id=ws_id, limit=1, offset=0)
    assert len(data_one["items"]) == 1
    assert data_one["total"] == total  # total reflects the full count, not the page

    data_p1 = _audit(client, workspace_id=ws_id, limit=1, offset=1)
    assert len(data_p1["items"]) == 1
    assert data_p1["items"][0]["id"] != data_one["items"][0]["id"]

    overflow = _audit(client, workspace_id=ws_id, limit=10, offset=total + 999)
    assert overflow["items"] == []
    assert overflow["total"] == total  # total is still accurate


def test_filter_limit_invalid_rejected(seeded) -> None:
    r = seeded.client.get("/api/admin/audit", params={"limit": 0})
    assert r.status_code == 422

    r = seeded.client.get("/api/admin/audit", params={"limit": 501})
    assert r.status_code == 422


def test_response_fields_present(seeded) -> None:
    data = _audit(seeded.client, workspace_id=seeded.workspace_id, limit=1, offset=0)
    assert "total" in data
    assert "items" in data
    assert len(data["items"]) == 1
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
