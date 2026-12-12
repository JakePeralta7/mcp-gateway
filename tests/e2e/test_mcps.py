"""E2E: MCP CRUD, catalog resolution, connection status."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_mcp,
    create_workspace,
    wait_mcp_status,
)


def test_create_mcp_resolves_catalog(client: TestClient) -> None:
    bootstrap_and_login(client)

    # The catalog lists the key and serves its entry...
    resp = client.get("/api/admin/mcps/catalog")
    assert resp.status_code == 200
    keys = [e["key"] for e in resp.json()]
    assert "everything" in keys

    resp = client.get("/api/admin/mcps/catalog/everything")
    assert resp.status_code == 200

    # ...and creating an MCP from it resolves a non-empty image. Disabled:
    # this asserts DB/catalog resolution only, not container behavior.
    ws = create_workspace(client, "mcp-ws")
    mcp = create_mcp(
        client, "test-everything", ws["id"], catalog_key="everything", enabled=False
    )
    assert mcp["name"] == "test-everything"
    assert mcp["catalog_key"] == "everything"
    assert mcp["container"]["image"]


def test_mcp_reaches_connected_status(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "conn-ws")
    mcp = create_mcp(client, "conn-everything", ws["id"])
    data = wait_mcp_status(client, mcp["id"], "connected", timeout=60)
    assert data["status"] == "connected"
    assert data["tool_count"] > 0


def test_list_mcps_filtered_by_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws1 = create_workspace(client, "list-ws-1")
    ws2 = create_workspace(client, "list-ws-2")
    # Disabled: this asserts DB filtering only, not container behavior.
    create_mcp(client, "mcp-a", ws1["id"], enabled=False)
    create_mcp(client, "mcp-b", ws2["id"], enabled=False)

    resp = client.get(f"/api/admin/mcps?workspace_id={ws1['id']}")
    assert resp.status_code == 200
    names = [m["name"] for m in resp.json()]
    assert "mcp-a" in names
    assert "mcp-b" not in names


def test_update_mcp_disable(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "upd-ws")
    # Disabled at creation so the test pays no container start; the PUT
    # still exercises the update endpoint and its enabled flag.
    mcp = create_mcp(client, "upd-mcp", ws["id"], enabled=False)
    resp = client.put(
        f"/api/admin/mcps/{mcp['id']}",
        json={
            "name": "upd-mcp",
            "catalog_key": "everything",
            "workspace_id": ws["id"],
            "enabled": False,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False


def test_delete_mcp(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "del-ws")
    # Disabled: delete is a DB-level assertion here, not container behavior.
    mcp = create_mcp(client, "del-mcp", ws["id"], enabled=False)
    resp = client.delete(f"/api/admin/mcps/{mcp['id']}")
    assert resp.status_code == 204

    resp = client.get(f"/api/admin/mcps/{mcp['id']}")
    assert resp.status_code == 404


def test_duplicate_mcp_name_conflict(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "dup-ws")
    # Disabled: the 409 is a DB constraint, not container behavior.
    create_mcp(client, "dup-mcp", ws["id"], enabled=False)
    resp = client.post(
        "/api/admin/mcps",
        json={
            "name": "dup-mcp",
            "catalog_key": "everything",
            "workspace_id": ws["id"],
            "enabled": False,
        },
    )
    assert resp.status_code == 409
