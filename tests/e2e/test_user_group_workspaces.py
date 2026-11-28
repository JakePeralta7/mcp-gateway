"""E2E: User management, groups, and workspace sharing with role enforcement."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_oidc_user,
    create_workspace,
    login_oidc_user,
)

# --- User management ---


def test_admin_list_users_includes_oidc_users_and_count(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "listed-user")
    ws = create_workspace(client, "listed-ws")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": user["id"], "role": "member"},
    )

    resp = client.get("/api/admin/users")
    assert resp.status_code == 200
    listed = next(u for u in resp.json() if u["id"] == user["id"])
    assert listed["username"] == "listed-user"
    assert listed["workspace_count"] == 1

    # enabled filter
    client.patch(f"/api/admin/users/{user['id']}", json={"enabled": False})
    disabled = client.get("/api/admin/users", params={"enabled": "false"}).json()
    assert any(u["id"] == user["id"] for u in disabled)
    enabled = client.get("/api/admin/users", params={"enabled": "true"}).json()
    assert not any(u["id"] == user["id"] for u in enabled)


def test_admin_get_user_detail(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "alice")
    resp = client.get(f"/api/admin/users/{user['id']}")
    assert resp.status_code == 200
    assert resp.json()["username"] == "alice"
    assert resp.json()["enabled"] is True


def test_admin_update_user(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "bob")
    resp = client.patch(
        f"/api/admin/users/{user['id']}",
        json={"display_name": "Bob Updated", "email": "bob@new.example.com"},
    )
    assert resp.status_code == 200
    assert resp.json()["display_name"] == "Bob Updated"
    assert resp.json()["email"] == "bob@new.example.com"


def test_admin_disable_user_revokes_session(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "carol")

    # Log in as the user and confirm access works.
    admin_cookies = dict(client.cookies)
    login_oidc_user(client, user["id"])
    assert client.get("/api/me").json()["username"] == "carol"

    # Admin disables the user.
    client.cookies.clear()
    client.cookies.update(admin_cookies)
    resp = client.patch(f"/api/admin/users/{user['id']}", json={"enabled": False})
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False

    # User's old session no longer works.
    client.cookies.clear()
    login_oidc_user(client, user["id"])  # issues a fresh session on a disabled user
    resp = client.get("/api/me")
    assert resp.status_code == 403


def test_admin_delete_user(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "dave")
    resp = client.delete(f"/api/admin/users/{user['id']}")
    assert resp.status_code == 204
    assert client.get(f"/api/admin/users/{user['id']}").status_code == 404


def test_me_includes_workspace_memberships(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "eve")
    ws = create_workspace(client, "eve-ws")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": user["id"], "role": "admin"},
    )

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    me = client.get("/api/me").json()
    assert any(m["workspace_id"] == ws["id"] and m["role"] == "admin" for m in me["workspaces"])


# --- User-created workspaces ---


def test_oidc_user_can_create_owned_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    admin_cookies = dict(client.cookies)
    user = create_oidc_user(client, "workspace-owner")

    client.cookies.clear()
    login_oidc_user(client, user["id"])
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

    catalog = client.get(f"/api/workspaces/{ws['id']}/mcp-catalog")
    assert catalog.status_code == 200
    assert isinstance(catalog.json(), list)

    # The creation is attributed to the OIDC user, not the bootstrap admin.
    client.cookies.clear()
    client.cookies.update(admin_cookies)
    audit = client.get(f"/api/admin/audit?workspace_id={ws['id']}&limit=200").json()
    row = next(i for i in audit["items"] if i["operation"] == "workspace_created")
    assert row["actor_type"] == "user"
    assert row["actor_name"] == user["username"]


def test_oidc_user_workspace_create_conflicts_and_auth(client: TestClient) -> None:
    bootstrap_and_login(client)
    admin_cookies = dict(client.cookies)
    create_workspace(client, "taken-name")
    user = create_oidc_user(client, "conflicted-owner")

    client.cookies.clear()
    login_oidc_user(client, user["id"])

    resp = client.post("/api/workspaces", json={"name": "taken-name"})
    assert resp.status_code == 409
    resp = client.post("/api/workspaces", json={"name": "taken name"})
    assert resp.status_code == 409

    # Admin accounts keep the global admin endpoint.
    client.cookies.clear()
    client.cookies.update(admin_cookies)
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

    resp = client.delete(f"/api/admin/groups/{group['id']}")
    assert resp.status_code == 204


def test_group_duplicate_name_conflict(client: TestClient) -> None:
    bootstrap_and_login(client)
    client.post("/api/admin/groups", json={"name": "team-a"})
    resp = client.post("/api/admin/groups", json={"name": "team-a"})
    assert resp.status_code == 409


def test_group_member_crud(client: TestClient) -> None:
    bootstrap_and_login(client)
    group = client.post("/api/admin/groups", json={"name": "team"}).json()
    user = create_oidc_user(client, "frank")

    resp = client.post(
        f"/api/admin/groups/{group['id']}/members",
        json={"user_id": user["id"], "role": "owner"},
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "owner"

    members = client.get(f"/api/admin/groups/{group['id']}/members").json()
    assert len(members) == 1
    assert members[0]["username"] == "frank"

    resp = client.patch(
        f"/api/admin/groups/{group['id']}/members/{user['id']}",
        json={"role": "member"},
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "member"

    resp = client.delete(f"/api/admin/groups/{group['id']}/members/{user['id']}")
    assert resp.status_code == 204
    assert client.get(f"/api/admin/groups/{group['id']}/members").json() == []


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
        json={"user_id": user["id"]},
    )
    assert resp.status_code == 201

    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    grace = next(m for m in members if m["user_id"] == user["id"])
    assert grace["role"] == "admin"

    # Removing from the group removes the workspace membership.
    client.delete(f"/api/admin/groups/{group['id']}/members/{user['id']}")
    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    assert not any(m["user_id"] == user["id"] for m in members)


def test_group_membership_is_labelled_and_not_individually_editable(client: TestClient) -> None:
    bootstrap_and_login(client)
    group = client.post("/api/admin/groups", json={"name": "managed-team"}).json()
    ws = create_workspace(client, "managed-ws")
    assert client.post(
        f"/api/workspaces/{ws['id']}/groups",
        json={"group_id": group["id"], "role": "admin"},
    ).status_code == 201
    user = create_oidc_user(client, "gina")
    assert client.post(
        f"/api/admin/groups/{group['id']}/members",
        json={"user_id": user["id"]},
    ).status_code == 201

    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    member = next(m for m in members if m["user_id"] == user["id"])
    assert member["source_group_id"] == group["id"]
    assert member["source_group_name"] == "managed-team"

    resp = client.patch(
        f"/api/workspaces/{ws['id']}/members/{user['id']}", json={"role": "member"}
    )
    assert resp.status_code == 400
    assert client.delete(f"/api/workspaces/{ws['id']}/members/{user['id']}").status_code == 400


def test_individual_membership_survives_group_removal(client: TestClient) -> None:
    bootstrap_and_login(client)
    group = client.post("/api/admin/groups", json={"name": "survival-team"}).json()
    ws = create_workspace(client, "survival-ws")
    user = create_oidc_user(client, "henry")

    # Add user individually first.
    client.post(
        f"/api/workspaces/{ws['id']}/members",
        json={"user_id": user["id"], "role": "owner"},
    )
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
    owner = create_oidc_user(client, "last-owner")
    second = create_oidc_user(client, "second-owner")
    assert client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": owner["id"], "role": "owner"},
    ).status_code == 201

    resp = client.patch(
        f"/api/workspaces/{ws['id']}/members/{owner['id']}", json={"role": "member"}
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "cannot demote the last owner"

    # Once a second owner exists, demotion is allowed.
    assert client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": second["id"], "role": "owner"},
    ).status_code == 201
    assert client.patch(
        f"/api/workspaces/{ws['id']}/members/{owner['id']}", json={"role": "member"}
    ).status_code == 200


# --- Self-service workspace sharing + role enforcement ---


def test_workspace_owner_can_invite_member(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "owner-ws")
    owner = create_oidc_user(client, "ivy")
    invitee = create_oidc_user(client, "jack")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": owner["id"], "role": "owner"},
    )

    client.cookies.clear()
    login_oidc_user(client, owner["id"])
    resp = client.post(
        f"/api/workspaces/{ws['id']}/members",
        json={"user_id": invitee["id"], "role": "member"},
    )
    assert resp.status_code == 201
    assert resp.json()["username"] == "jack"


def test_workspace_member_cannot_invite(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "restricted-ws")
    member = create_oidc_user(client, "kate")
    invitee = create_oidc_user(client, "liam")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": member["id"], "role": "member"},
    )

    client.cookies.clear()
    login_oidc_user(client, member["id"])
    resp = client.post(
        f"/api/workspaces/{ws['id']}/members",
        json={"user_id": invitee["id"], "role": "member"},
    )
    assert resp.status_code == 403


def test_workspace_admin_can_list_invitable_users_and_groups(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "invitable-ws")
    group = client.post("/api/admin/groups", json={"name": "invitable-team"}).json()
    admin = create_oidc_user(client, "rita")
    other = create_oidc_user(client, "sam")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": admin["id"], "role": "admin"},
    )

    client.cookies.clear()
    login_oidc_user(client, admin["id"])

    users_resp = client.get(f"/api/workspaces/{ws['id']}/invitable-users")
    assert users_resp.status_code == 200
    assert any(u["username"] == other["username"] for u in users_resp.json())

    groups_resp = client.get(f"/api/workspaces/{ws['id']}/invitable-groups")
    assert groups_resp.status_code == 200
    assert any(g["id"] == group["id"] for g in groups_resp.json())


def test_workspace_member_cannot_list_invitable(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "no-invitable-ws")
    member = create_oidc_user(client, "tina")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": member["id"], "role": "member"},
    )

    client.cookies.clear()
    login_oidc_user(client, member["id"])
    assert client.get(f"/api/workspaces/{ws['id']}/invitable-users").status_code == 403
    assert client.get(f"/api/workspaces/{ws['id']}/invitable-groups").status_code == 403


def test_only_owner_can_grant_owner_role(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "grant-ws")
    admin = create_oidc_user(client, "mia")
    target = create_oidc_user(client, "noah")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": admin["id"], "role": "admin"},
    )
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": target["id"], "role": "member"},
    )

    client.cookies.clear()
    login_oidc_user(client, admin["id"])
    resp = client.patch(
        f"/api/workspaces/{ws['id']}/members/{target['id']}",
        json={"role": "owner"},
    )
    assert resp.status_code == 403


def test_user_sees_only_their_workspaces(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws_a = create_workspace(client, "visible-ws")
    ws_b = create_workspace(client, "hidden-ws")
    user = create_oidc_user(client, "olivia")
    client.post(
        f"/api/admin/workspaces/{ws_a['id']}/members",
        json={"user_id": user["id"], "role": "member"},
    )

    client.cookies.clear()
    login_oidc_user(client, user["id"])
    resp = client.get("/api/workspaces")
    assert resp.status_code == 200
    ids = [w["id"] for w in resp.json()]
    assert ws_a["id"] in ids
    assert ws_b["id"] not in ids


def test_transfer_ownership(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "transfer-ws")
    owner = create_oidc_user(client, "peter")
    successor = create_oidc_user(client, "quinn")
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": owner["id"], "role": "owner"},
    )
    client.post(
        f"/api/admin/workspaces/{ws['id']}/members",
        json={"user_id": successor["id"], "role": "member"},
    )

    client.cookies.clear()
    login_oidc_user(client, owner["id"])
    resp = client.post(
        f"/api/workspaces/{ws['id']}/transfer",
        json={"new_owner_id": successor["id"]},
    )
    assert resp.status_code == 204

    members = client.get(f"/api/workspaces/{ws['id']}/members").json()
    assert next(m for m in members if m["user_id"] == owner["id"])["role"] == "admin"
    assert next(m for m in members if m["user_id"] == successor["id"])["role"] == "owner"
