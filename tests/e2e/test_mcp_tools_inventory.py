"""E2E: admin MCP tool inventory (C3).

The connected case needs the full e2e stack (Postgres, ClickHouse, Docker)
because the "everything" MCP must actually launch and answer tools/list. The
auth, 404 and disabled cases are DB-only.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_mcp,
    create_oidc_user,
    create_workspace,
    login_oidc_user,
    wait_mcp_status,
)

SAFE_TOP_LEVEL = {
    "mcp_id",
    "mcp_name",
    "workspace_id",
    "workspace_name",
    "status",
    "connected",
    "reason",
    "total",
    "returned",
    "offset",
    "schema_included",
    "schema_truncated",
    "tools",
}

SAFE_TOOL = {
    "name",
    "title",
    "description",
    "tool_class",
    "read_only_hint",
    "destructive_hint",
    "idempotent_hint",
    "open_world_hint",
    "input_schema",
    "input_schema_bytes",
    "input_schema_truncated",
}


def test_tools_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/admin/mcps/1/tools")
    assert resp.status_code == 401


def test_tools_rejects_non_admin_session(client: TestClient) -> None:
    bootstrap_and_login(client)
    # require_admin treats a non-admin user session as no admin session
    # (there is no admin identity to authorize), so the answer is 401.
    user = create_oidc_user(client, "tool-reader")
    login_oidc_user(client, user["id"])
    resp = client.get("/api/admin/mcps/1/tools")
    assert resp.status_code == 401


def test_tools_missing_mcp_404(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/admin/mcps/99999/tools")
    assert resp.status_code == 404


def test_tools_disabled_mcp_returns_honest_empty_inventory(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "tools-disabled-ws")
    mcp = create_mcp(client, "tools-disabled", ws["id"], enabled=False)

    resp = client.get(f"/api/admin/mcps/{mcp['id']}/tools")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == SAFE_TOP_LEVEL
    assert body["connected"] is False
    assert body["status"] == "disabled"
    assert body["reason"]
    assert body["tools"] == []
    assert body["total"] == 0
    assert body["returned"] == 0


def test_tools_connected_inventory_filter_pagination_and_schema(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "tools-connected-ws")
    mcp = create_mcp(client, "tools-connected", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=120)
    base = f"/api/admin/mcps/{mcp['id']}/tools"

    resp = client.get(base)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == SAFE_TOP_LEVEL
    assert body["connected"] is True
    assert body["status"] == "connected"
    assert body["reason"] is None
    assert body["mcp_id"] == mcp["id"]
    assert body["mcp_name"] == "tools-connected"
    assert body["workspace_id"] == ws["id"]
    assert body["workspace_name"] == "tools-connected-ws"
    assert body["total"] > 1
    assert body["returned"] == len(body["tools"]) <= 50
    assert body["offset"] == 0
    assert body["schema_included"] is False
    assert body["schema_truncated"] is False
    names = [item["name"] for item in body["tools"]]
    assert names == sorted(names)
    assert "echo" in names
    for item in body["tools"]:
        assert set(item) == SAFE_TOOL
        assert item["tool_class"] in {"read", "write", "destructive"}
        assert item["input_schema"] is None
        assert item["input_schema_bytes"] is None
        assert item["input_schema_truncated"] is False
        if item["description"] is not None:
            assert len(item["description"]) <= 1000
    # Never env, headers, container config, raw annotations or output schemas.
    for forbidden in ("env", "headers", "container", "annotations", "output_schema", "meta"):
        assert forbidden not in body

    paged = client.get(base, params={"limit": 1, "offset": 1}).json()
    assert paged["returned"] == 1
    assert paged["offset"] == 1
    assert paged["total"] == body["total"]
    assert [item["name"] for item in paged["tools"]] == [names[1]]

    filtered = client.get(base, params={"tool": "echo"}).json()
    assert filtered["total"] == 1
    assert filtered["returned"] == 1
    assert [item["name"] for item in filtered["tools"]] == ["echo"]

    with_schema = client.get(base, params={"tool": "echo", "include_schema": "true"}).json()
    assert with_schema["schema_included"] is True
    echo = with_schema["tools"][0]
    assert echo["input_schema"] is not None
    assert echo["input_schema_bytes"] > 0
    assert echo["input_schema_bytes"] <= 8192
    assert echo["input_schema_truncated"] is False
    assert with_schema["schema_truncated"] is False

    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"tool": ""}):
        assert client.get(base, params=params).status_code == 422
