"""E2E: workspace admins/owners manage their own agents via the user API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    add_workspace_member,
    as_user,
    bootstrap_and_login,
    create_workspace,
)


def test_workspace_admin_can_manage_own_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-self-service")
    user = add_workspace_member(client, ws["id"], "agent-admin")

    with as_user(client, user["id"]):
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
    user = add_workspace_member(client, ws["id"], "agent-member", role="member")

    with as_user(client, user["id"]):
        resp = client.post(
            "/api/user/agents", json={"name": "nope", "workspace_id": ws["id"]}
        )
        assert resp.status_code == 403


def test_user_cannot_manage_another_users_agent(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "agent-ownership")
    owner = add_workspace_member(client, ws["id"], "agent-owner")
    other = add_workspace_member(client, ws["id"], "agent-other")

    with as_user(client, owner["id"]):
        created = client.post(
            "/api/user/agents", json={"name": "owned", "workspace_id": ws["id"]}
        )
        assert created.status_code == 201, created.text
        agent_id = created.json()["id"]

    with as_user(client, other["id"]):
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
    user = add_workspace_member(client, ws["id"], "agent-demoted")

    with as_user(client, user["id"]):
        created = client.post(
            "/api/user/agents",
            json={"name": "before-demotion", "workspace_id": ws["id"]},
        )
        assert created.status_code == 201, created.text
        agent_id = created.json()["id"]

    # The admin session is restored by as_user; demote the user to member.
    demoted = client.patch(
        f"/api/workspaces/{ws['id']}/members/{user['id']}", json={"role": "member"}
    )
    assert demoted.status_code == 200, demoted.text

    with as_user(client, user["id"]):
        assert (
            client.post(
                "/api/user/agents",
                json={"name": "after-demotion", "workspace_id": ws["id"]},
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
