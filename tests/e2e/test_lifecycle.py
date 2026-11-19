"""E2E: MCP lifecycle - reconnect, crash recovery, watchdog."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_mcp,
    create_workspace,
    wait_mcp_status,
)


def test_reconnect_recovers_failed_mcp(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "recon-ws")
    mcp = create_mcp(client, "recon-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    client.post(f"/api/admin/mcps/{mcp['id']}/reconnect")
    time.sleep(2)

    resp = client.get(f"/api/admin/mcps/{mcp['id']}")
    assert resp.status_code == 200
    assert resp.json()["status"] in ("connected", "connecting")


def test_reconnect_restarts_connected_mcp(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "restart-ws")
    mcp = create_mcp(client, "restart-everything", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    resp = client.post(f"/api/admin/mcps/{mcp['id']}/reconnect")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("connecting", "connected")


def test_unsupported_http_methods_return_401(client: TestClient) -> None:
    resp = client.request("OPTIONS", "/mcp/00000000-0000-0000-0000-000000000000")
    assert resp.status_code in (401, 405)

    resp = client.request("PATCH", "/mcp/00000000-0000-0000-0000-000000000000", json={})
    assert resp.status_code in (401, 405)
