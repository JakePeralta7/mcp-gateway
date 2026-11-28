"""E2E: Policy CRUD and permission management."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_mcp,
    create_policy,
    create_workspace,
)


def test_create_policy(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "pol-ws")
    mcp = create_mcp(client, "pol-mcp", ws["id"])
    policy = create_policy(
        client,
        "test-policy",
        [{"mcp_id": mcp["id"], "tool_name": "echo"}],
        ws["id"],
    )
    assert policy["name"] == "test-policy"
    assert len(policy["permissions"]) == 1
    assert policy["permissions"][0]["mcp_name"] == "pol-mcp"


def test_list_policies(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "list-pol-ws")
    mcp = create_mcp(client, "list-pol-mcp", ws["id"])
    create_policy(client, "pol-a", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"])
    create_policy(client, "pol-b", [{"mcp_id": mcp["id"], "tool_name": "add"}], ws["id"])

    resp = client.get(f"/api/admin/policies?workspace_id={ws['id']}")
    assert resp.status_code == 200
    names = [p["name"] for p in resp.json()]
    assert "pol-a" in names
    assert "pol-b" in names


def test_get_policy(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "get-pol-ws")
    mcp = create_mcp(client, "get-pol-mcp", ws["id"])
    policy = create_policy(
        client, "get-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    resp = client.get(f"/api/admin/policies/{policy['id']}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "get-pol"


def test_update_policy_permissions(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "upd-pol-ws")
    mcp = create_mcp(client, "upd-pol-mcp", ws["id"])
    policy = create_policy(
        client, "upd-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )

    resp = client.put(
        f"/api/admin/policies/{policy['id']}",
        json={
            "name": "upd-pol",
            "workspace_id": ws["id"],
            "permissions": [{"mcp_id": mcp["id"], "tool_name": "add"}],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["permissions"][0]["tool_name"] == "add"


def test_mixed_hitl_permissions_round_trip_on_update(client: TestClient) -> None:
    """Per-tool HITL flags must not be flattened when a policy is edited."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "hitl-mixed-ws")
    mcp = create_mcp(client, "hitl-mixed-mcp", ws["id"])
    permissions = [
        {"mcp_id": mcp["id"], "tool_name": "echo", "requires_hitl": True},
        {"mcp_id": mcp["id"], "tool_name": "add", "requires_hitl": False},
    ]
    created = client.post(
        "/api/admin/policies",
        json={"name": "hitl-mixed", "workspace_id": ws["id"], "permissions": permissions},
    )
    assert created.status_code == 201, created.text

    resp = client.put(
        f"/api/admin/policies/{created.json()['id']}",
        json={"name": "hitl-mixed", "workspace_id": ws["id"], "permissions": permissions},
    )
    assert resp.status_code == 200, resp.text
    hitl = {p["tool_name"]: p["requires_hitl"] for p in resp.json()["permissions"]}
    assert hitl == {"echo": True, "add": False}


def test_delete_policy(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "del-pol-ws")
    mcp = create_mcp(client, "del-pol-mcp", ws["id"])
    policy = create_policy(
        client, "del-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    resp = client.delete(f"/api/admin/policies/{policy['id']}")
    assert resp.status_code == 204


def test_cross_workspace_permission_rejection(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws1 = create_workspace(client, "cross-ws-1")
    ws2 = create_workspace(client, "cross-ws-2")
    mcp = create_mcp(client, "cross-mcp", ws1["id"])

    resp = client.post(
        "/api/admin/policies",
        json={
            "name": "bad-policy",
            "workspace_id": ws2["id"],
            "permissions": [{"mcp_id": mcp["id"], "tool_name": "echo"}],
        },
    )
    assert resp.status_code == 400


def test_permissions_endpoint(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "perm-ws")
    mcp = create_mcp(client, "perm-mcp", ws["id"])
    policy = create_policy(
        client, "perm-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    resp = client.put(
        f"/api/admin/policies/{policy['id']}/permissions",
        json=[{"mcp_id": mcp["id"], "tool_name": "add"}],
    )
    assert resp.status_code == 200
    assert resp.json()["permissions"][0]["tool_name"] == "add"
