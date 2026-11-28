"""E2E: Agent CRUD, key rotation, tool preview."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_policy,
    create_workspace,
    wait_mcp_status,
)


def test_create_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-ws")
    mcp = create_mcp(client, "agent-mcp", ws["id"])
    policy = create_policy(
        client, "agent-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    agent = create_agent(client, "test-agent", [policy["id"]], ws["id"])
    assert agent["name"] == "test-agent"
    assert agent["api_key"].startswith("mcpk_")
    assert len(agent["policies"]) == 1


def test_list_agents(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "list-ag-ws")
    mcp = create_mcp(client, "list-ag-mcp", ws["id"])
    policy = create_policy(
        client, "list-ag-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    create_agent(client, "agent-a", [policy["id"]], ws["id"])
    create_agent(client, "agent-b", [policy["id"]], ws["id"])

    resp = client.get(f"/api/admin/agents?workspace_id={ws['id']}")
    assert resp.status_code == 200
    names = [a["name"] for a in resp.json()]
    assert "agent-a" in names
    assert "agent-b" in names


def test_get_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "get-ag-ws")
    mcp = create_mcp(client, "get-ag-mcp", ws["id"])
    policy = create_policy(
        client, "get-ag-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    agent = create_agent(client, "get-agent", [policy["id"]], ws["id"])
    resp = client.get(f"/api/admin/agents/{agent['id']}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "get-agent"


def test_update_agent_disable(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "upd-ag-ws")
    agent = create_agent(client, "upd-agent", [], ws["id"])
    resp = client.put(
        f"/api/admin/agents/{agent['id']}",
        json={"name": "upd-agent", "workspace_id": ws["id"], "enabled": False},
    )
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False


def test_full_payload_toggle_preserves_oidc_owner_and_exposure(client: TestClient) -> None:
    """The UI toggle sends the whole agent; OIDC owner/exposure must survive it."""
    from tests.e2e.conftest import create_oidc_user

    bootstrap_and_login(client)
    ws = create_workspace(client, "toggle-agent-ws")
    owner = create_oidc_user(client, "toggle-owner")
    created = client.post(
        "/api/admin/agents",
        json={
            "name": "toggle-agent",
            "workspace_id": ws["id"],
            "auth_type": "oidc",
            "owner_user_id": owner["id"],
            "tool_exposure_mode": "search",
        },
    )
    assert created.status_code == 201, created.text
    agent = created.json()

    resp = client.put(
        f"/api/admin/agents/{agent['id']}",
        json={
            "name": agent["name"],
            "workspace_id": ws["id"],
            "enabled": False,
            "auth_type": agent["auth_type"],
            "owner_user_id": agent["owner_user_id"],
            "tool_exposure_mode": agent["tool_exposure_mode"],
            "policy_ids": [p["id"] for p in agent["policies"]],
        },
    )
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    assert updated["enabled"] is False
    assert updated["owner_user_id"] == owner["id"]
    assert updated["tool_exposure_mode"] == "search"


def test_rotate_api_key(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "rot-ag-ws")
    agent = create_agent(client, "rot-agent", [], ws["id"])
    old_prefix = agent["key_prefix"]

    resp = client.post(f"/api/admin/agents/{agent['id']}/rotate-key")
    assert resp.status_code == 200
    new_data = resp.json()
    assert new_data["key_prefix"] != old_prefix
    assert new_data["api_key"].startswith("mcpk_")


def test_tool_preview(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "preview-ws")
    mcp = create_mcp(client, "preview-mcp", ws["id"])
    wait_mcp_status(client, mcp["id"], "connected", timeout=60)

    policy = create_policy(
        client,
        "preview-pol",
        [{"mcp_id": mcp["id"], "tool_name": None}],
        ws["id"],
    )
    agent = create_agent(client, "preview-agent", [policy["id"]], ws["id"])

    resp = client.get(f"/api/admin/agents/{agent['id']}/tools")
    assert resp.status_code == 200
    tools = resp.json()
    assert len(tools) > 0
    all_tool_names = [t for p in tools for t in p["tools"]]
    assert any("echo" in t for t in all_tool_names)


def test_delete_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "del-ag-ws")
    agent = create_agent(client, "del-agent", [], ws["id"])
    resp = client.delete(f"/api/admin/agents/{agent['id']}")
    assert resp.status_code == 204


def test_duplicate_agent_name_conflict(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "dup-ag-ws")
    create_agent(client, "dup-agent", [], ws["id"])
    resp = client.post(
        "/api/admin/agents",
        json={"name": "dup-agent", "workspace_id": ws["id"]},
    )
    assert resp.status_code == 409


def test_agent_workspace_immutability(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws1 = create_workspace(client, "immut-ws-1")
    ws2 = create_workspace(client, "immut-ws-2")
    agent = create_agent(client, "immut-agent", [], ws1["id"])
    resp = client.put(
        f"/api/admin/agents/{agent['id']}",
        json={"name": "immut-agent", "workspace_id": ws2["id"]},
    )
    assert resp.status_code == 400
