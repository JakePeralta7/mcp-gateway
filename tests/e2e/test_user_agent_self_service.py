"""E2E: workspace admins/owners manage their own agents via the user API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_oidc_user,
    create_workspace,
    login_oidc_user,
)


def _admin_member(client: TestClient, workspace_id: int, username: str) -> dict:
    user = create_oidc_user(client, username)
    added = client.post(
        f"/api/workspaces/{workspace_id}/members",
        json={"user_id": user["id"], "role": "admin"},
    )
    assert added.status_code == 201, added.text
    return user


def test_workspace_admin_can_manage_own_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-self-service")
    user = _admin_member(client, ws["id"], "agent-admin")

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    created = client.post(
        "/api/user/agents",
        json={
            "name": "my-agent",
            "workspace_id": ws["id"],
            "enabled": True,
            "tool_exposure_mode": "search",
        },
    )
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent["owner_user_id"] == user["id"]
    assert agent["tool_exposure_mode"] == "search"
    assert agent["api_key"]

    updated = client.put(
        f"/api/user/agents/{agent['id']}",
        json={
            "name": "renamed-agent",
            "workspace_id": ws["id"],
            "enabled": False,
            "auth_type": "api_key",
            "tool_exposure_mode": "full",
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "renamed-agent"
    assert updated.json()["enabled"] is False
    assert updated.json()["tool_exposure_mode"] == "full"

    rotated = client.post(f"/api/user/agents/{agent['id']}/rotate-key")
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["api_key"] != agent["api_key"]

    listed = client.get(f"/api/workspaces/{ws['id']}/agents").json()
    assert [a["id"] for a in listed] == [agent["id"]]

    deleted = client.delete(f"/api/user/agents/{agent['id']}")
    assert deleted.status_code == 204, deleted.text
    assert client.get(f"/api/workspaces/{ws['id']}/agents").json() == []


def test_workspace_member_cannot_create_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-member-denied")
    user = create_oidc_user(client, "agent-member")
    added = client.post(
        f"/api/workspaces/{ws['id']}/members",
        json={"user_id": user["id"], "role": "member"},
    )
    assert added.status_code == 201, added.text

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    resp = client.post(
        "/api/user/agents", json={"name": "nope", "workspace_id": ws["id"]}
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "insufficient_workspace_role"


def test_user_cannot_manage_another_users_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-ownership")
    owner = _admin_member(client, ws["id"], "agent-owner")
    other = _admin_member(client, ws["id"], "agent-other")

    client.cookies.clear()
    login_oidc_user(client, owner["id"])
    created = client.post(
        "/api/user/agents", json={"name": "owned", "workspace_id": ws["id"]}
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    client.cookies.clear()
    login_oidc_user(client, other["id"])
    assert client.get(f"/api/user/agents/{agent_id}").status_code == 404
    assert (
        client.put(
            f"/api/user/agents/{agent_id}",
            json={"name": "hijack", "workspace_id": ws["id"]},
        ).status_code
        == 404
    )
    assert client.post(f"/api/user/agents/{agent_id}/rotate-key").status_code == 404
    assert client.delete(f"/api/user/agents/{agent_id}").status_code == 404
    # The workspace read view is shared; management stays owner-scoped.
    assert [a["id"] for a in client.get(f"/api/workspaces/{ws['id']}/agents").json()] == [
        agent_id
    ]


def test_demoted_admin_loses_agent_management(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-demotion")
    user = _admin_member(client, ws["id"], "agent-demoted")

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    created = client.post(
        "/api/user/agents", json={"name": "before-demotion", "workspace_id": ws["id"]}
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    client.cookies.clear()
    bootstrap_and_login(client)
    demoted = client.patch(
        f"/api/workspaces/{ws['id']}/members/{user['id']}", json={"role": "member"}
    )
    assert demoted.status_code == 200, demoted.text

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    assert (
        client.post(
            "/api/user/agents", json={"name": "after-demotion", "workspace_id": ws["id"]}
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/api/user/agents/{agent_id}",
            json={"name": "after-demotion", "workspace_id": ws["id"]},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/user/agents/{agent_id}").status_code == 403
