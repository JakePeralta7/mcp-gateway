"""E2E: User management, groups, and workspace sharing with role enforcement."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    add_workspace_member,
    as_user,
    bootstrap_and_login,
    create_oidc_user,
    create_workspace,
)

# --- User management ---


def test_admin_list_users_includes_oidc_users_and_count(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "listed-ws")
    user = add_workspace_member(client, ws["id"], "listed-user", role="member")

    resp = client.get("/api/admin/users")
    assert resp.status_code == 200
    listed = next(u for u in resp.json() if u["id"] == user["id"])
    assert listed["username"] == "listed-user"
    assert listed["workspace_count"] == 1

    detail = client.get(f"/api/admin/users/{user['id']}")
    assert detail.status_code == 200
    assert detail.json()["username"] == "listed-user"
    assert detail.json()["enabled"] is True

    updated = client.patch(
        f"/api/admin/users/{user['id']}",
        json={"display_name": "Listed Updated", "email": "listed@new.example.com"},
    )
    assert updated.status_code == 200
    assert updated.json()["display_name"] == "Listed Updated"
    assert updated.json()["email"] == "listed@new.example.com"

    # enabled filter
    client.patch(f"/api/admin/users/{user['id']}", json={"enabled": False})
    disabled = client.get("/api/admin/users", params={"enabled": "false"}).json()
    assert any(u["id"] == user["id"] for u in disabled)
    enabled = client.get("/api/admin/users", params={"enabled": "true"}).json()
    assert not any(u["id"] == user["id"] for u in enabled)

    resp = client.delete(f"/api/admin/users/{user['id']}")
    assert resp.status_code == 204
    assert client.get(f"/api/admin/users/{user['id']}").status_code == 404


def test_admin_disable_user_revokes_session(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "carol")

    # Log in as the user and confirm access works.
    with as_user(client, user["id"]):
        assert client.get("/api/me").json()["username"] == "carol"

    # Admin disables the user.
    resp = client.patch(f"/api/admin/users/{user['id']}", json={"enabled": False})
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False

    # The user's session no longer works.
    with as_user(client, user["id"]):
        resp = client.get("/api/me")
        assert resp.status_code == 403


# --- User-created workspaces ---


def test_oidc_user_can_create_owned_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "workspace-owner")

    with as_user(client, user["id"]):
        resp = client.post(
            "/api/workspaces",
            json={"name": "Owned Workspace", "description": "Created by an OIDC user"},
        )
        assert resp.status_code == 201, resp.text
        ws = resp.json()
        assert ws["name"] == "Owned Workspace"
        assert ws["slug"] == "owned-workspace"

        me = client.get("/api/me").json()
        assert any(m["workspace_id"] == ws["id"] and m["role"] == "owner" for m in me["workspaces"])
        assert any(w["id"] == ws["id"] for w in client.get("/api/workspaces").json())

        members = client.get(f"/api/workspaces/{ws['id']}/members").json()
        assert len(members) == 1
        assert members[0]["user_id"] == user["id"]
        assert members[0]["role"] == "owner"

    # The creation is attributed to the OIDC user, not the bootstrap admin.
    audit = client.get(f"/api/admin/audit?workspace_id={ws['id']}&limit=200").json()
    row = next(i for i in audit["items"] if i["operation"] == "workspace_created")
    assert row["actor_type"] == "user"
    assert row["actor_name"] == user["username"]


def test_oidc_user_workspace_create_conflicts_and_auth(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "taken-name")
    user = create_oidc_user(client, "conflicted-owner")

    with as_user(client, user["id"]):
        resp = client.post("/api/workspaces", json={"name": "taken-name"})
        assert resp.status_code == 409
        resp = client.post("/api/workspaces", json={"name": "taken name"})
        assert resp.status_code == 409

    # Admin accounts keep the global admin endpoint.
    resp = client.post("/api/workspaces", json={"name": "admin-via-user-route"})
    assert resp.status_code == 403

    client.cookies.clear()
    resp = client.post("/api/workspaces", json={"name": "anonymous"})
    assert resp.status_code == 401


# --- Groups ---


def test_group_crud(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.post("/api/admin/groups", json={"name": "engineering"})
    assert resp.status_code == 201
    group = resp.json()
    assert group["name"] == "engineering"
    assert group["slug"] == "engineering"

    resp = client.get(f"/api/admin/groups/{group['id']}")
    assert resp.status_code == 200

    resp = client.put(
        f"/api/admin/groups/{group['id']}",
        json={"name": "engineering-renamed", "description": " devs "},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "engineering-renamed"
    assert resp.json()["slug"] == "engineering"  # slug immutable

    resp = client.get("/api/admin/groups")
    assert any(g["name"] == "engineering-renamed" for g in resp.json())

    duplicate = client.post("/api/admin/groups", json={"name": "engineering-renamed"})
    assert duplicate.status_code == 409

    resp = client.delete(f"/api/admin/groups/{group['id']}")
    assert resp.status_code == 204


# --- Group → workspace membership propagation ---


def test_adding_user_to_shared_group_grants_workspace_access(client: TestClient) -> None:
    bootstrap_and_login(client)
    group = client.post("/api/admin/groups", json={"name": "shared-team"}).json()
    ws = create_workspace(client, "shared-ws")

    # Share the group with the workspace at admin role.
    resp = client.post(
        f"/api/workspaces/{ws['id']}/groups",
        json={"group_id": group["id"], "role": "admin"},
    )
    assert resp.status_code == 201

    # A new user joins the group → gets workspace admin membership automatically.
    user = create_oidc_user(client, "grace")
    resp = client.post(
        f"/api/admin/groups/{group['id']}/members",
        json={"user_id": user["id"], "role": "owner"},
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "owner"

    members = client.get(f"/api/admin/groups/{group['id']}/members").json()
    assert len(members) == 1
    assert members[0]["username"] == "grace"

    resp = client.patch(
        f"/api/admin/groups/{group['id']}/members/{user['id']}",
        json={"role": "member"},
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "member"

    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    grace = next(m for m in members if m["user_id"] == user["id"])
    assert grace["role"] == "admin"

    # Removing from the group removes the workspace membership.
    client.delete(f"/api/admin/groups/{group['id']}/members/{user['id']}")
    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    assert not any(m["user_id"] == user["id"] for m in members)
    assert client.get(f"/api/admin/groups/{group['id']}/members").json() == []


def test_group_membership_is_labelled_and_not_individually_editable(client: TestClient) -> None:
    bootstrap_and_login(client)
    group = client.post("/api/admin/groups", json={"name": "managed-team"}).json()
    ws = create_workspace(client, "managed-ws")
    assert (
        client.post(
            f"/api/workspaces/{ws['id']}/groups",
            json={"group_id": group["id"], "role": "admin"},
        ).status_code
        == 201
    )
    user = create_oidc_user(client, "gina")
    assert (
        client.post(
            f"/api/admin/groups/{group['id']}/members",
            json={"user_id": user["id"]},
        ).status_code
        == 201
    )

    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    member = next(m for m in members if m["user_id"] == user["id"])
    assert member["source_group_id"] == group["id"]
    assert member["source_group_name"] == "managed-team"

    resp = client.patch(f"/api/workspaces/{ws['id']}/members/{user['id']}", json={"role": "member"})
    assert resp.status_code == 400
    assert client.delete(f"/api/workspaces/{ws['id']}/members/{user['id']}").status_code == 400


def test_individual_membership_survives_group_removal(client: TestClient) -> None:
    bootstrap_and_login(client)
    group = client.post("/api/admin/groups", json={"name": "survival-team"}).json()
    ws = create_workspace(client, "survival-ws")
    user = add_workspace_member(client, ws["id"], "henry", role="owner")

    # Then share the group.
    client.post(
        f"/api/workspaces/{ws['id']}/groups",
        json={"group_id": group["id"], "role": "member"},
    )
    # Add user to the group (should not overwrite individual membership).
    client.post(
        f"/api/admin/groups/{group['id']}/members",
        json={"user_id": user["id"]},
    )
    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    henry = next(m for m in members if m["user_id"] == user["id"])
    assert henry["role"] == "owner"

    # Remove from group — individual membership stays.
    client.delete(f"/api/admin/groups/{group['id']}/members/{user['id']}")
    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    assert any(m["user_id"] == user["id"] and m["role"] == "owner" for m in members)


def test_last_owner_cannot_be_demoted(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "last-owner-ws")
    owner = add_workspace_member(client, ws["id"], "last-owner", role="owner")

    resp = client.patch(
        f"/api/workspaces/{ws['id']}/members/{owner['id']}", json={"role": "member"}
    )
    assert resp.status_code == 400

    # Once a second owner exists, demotion is allowed.
    second = add_workspace_member(client, ws["id"], "second-owner", role="owner")
    assert second["username"] == "second-owner"
    assert (
        client.patch(
            f"/api/workspaces/{ws['id']}/members/{owner['id']}", json={"role": "member"}
        ).status_code
        == 200
    )


# --- Self-service workspace sharing + role enforcement ---


@pytest.mark.parametrize(
    ("actor_role", "endpoint", "expected"),
    [
        ("owner", "invite", 201),
        ("admin", "invite", 201),
        ("member", "invite", 403),
        ("admin", "invitable-users", 200),
        ("admin", "invitable-groups", 200),
        ("member", "invitable-users", 403),
        ("member", "invitable-groups", 403),
        ("owner", "grant-owner", 200),
        ("admin", "grant-owner", 403),
        ("member", "grant-owner", 403),
    ],
)
def test_workspace_role_matrix(
    client: TestClient, actor_role: str, endpoint: str, expected: int
) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "matrix-ws")
    group = client.post("/api/admin/groups", json={"name": "matrix-team"}).json()
    other = create_oidc_user(client, "matrix-other")
    actor = add_workspace_member(client, ws["id"], "matrix-actor", role=actor_role)
    target: dict | None = None
    if endpoint == "grant-owner":
        target = add_workspace_member(client, ws["id"], "matrix-target", role="member")

    with as_user(client, actor["id"]):
        if endpoint == "invite":
            resp = client.post(
                f"/api/workspaces/{ws['id']}/members",
                json={"user_id": other["id"], "role": "member"},
            )
        elif endpoint == "grant-owner":
            assert target is not None
            resp = client.patch(
                f"/api/workspaces/{ws['id']}/members/{target['id']}",
                json={"role": "owner"},
            )
        else:
            resp = client.get(f"/api/workspaces/{ws['id']}/{endpoint}")

    assert resp.status_code == expected, resp.text
    if endpoint == "invite" and expected == 201:
        assert resp.json()["username"] == "matrix-other"
    if endpoint == "invitable-users" and expected == 200:
        assert any(u["username"] == other["username"] for u in resp.json())
    if endpoint == "invitable-groups" and expected == 200:
        assert any(g["id"] == group["id"] for g in resp.json())


def test_user_sees_only_their_workspaces(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws_a = create_workspace(client, "visible-ws")
    ws_b = create_workspace(client, "hidden-ws")
    user = add_workspace_member(client, ws_a["id"], "olivia", role="member")

    with as_user(client, user["id"]):
        resp = client.get("/api/workspaces")
        assert resp.status_code == 200
        ids = [w["id"] for w in resp.json()]
        assert ws_a["id"] in ids
        assert ws_b["id"] not in ids

        me = client.get("/api/me").json()
        assert any(
            m["workspace_id"] == ws_a["id"] and m["role"] == "member" for m in me["workspaces"]
        )


def test_transfer_ownership(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "transfer-ws")
    owner = add_workspace_member(client, ws["id"], "peter", role="owner")
    successor = add_workspace_member(client, ws["id"], "quinn", role="member")

    with as_user(client, owner["id"]):
        resp = client.post(
            f"/api/workspaces/{ws['id']}/transfer",
            json={"new_owner_id": successor["id"]},
        )
        assert resp.status_code == 204

    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    assert next(m for m in members if m["user_id"] == owner["id"])["role"] == "admin"
    assert next(m for m in members if m["user_id"] == successor["id"])["role"] == "owner"
