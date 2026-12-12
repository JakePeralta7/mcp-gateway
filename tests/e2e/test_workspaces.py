"""E2E: Workspace CRUD operations."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import bootstrap_and_login, create_workspace, get_workspace


def test_workspace_crud_lifecycle(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "ws-a")
    assert ws["id"] is not None
    create_workspace(client, "ws-b")

    resp = client.get("/api/admin/workspaces")
    assert resp.status_code == 200
    names = [w["name"] for w in resp.json()]
    assert "ws-a" in names
    assert "ws-b" in names
    assert "default" in names

    resp = client.get(f"/api/admin/workspaces/{ws['id']}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "ws-a"

    resp = client.put(
        f"/api/admin/workspaces/{ws['id']}",
        json={"name": "new-name"},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "new-name"

    assert client.get("/api/admin/workspaces/99999").status_code == 404

    other = get_workspace(client, "ws-b")
    resp = client.delete(f"/api/admin/workspaces/{other['id']}")
    assert resp.status_code == 204

    resp = client.get(f"/api/admin/workspaces/{other['id']}")
    assert resp.status_code == 404


def test_workspace_slug_is_stable_across_rename(client: TestClient) -> None:
    """Slug is part of the tool namespace; a rename must not change it."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "original-name")
    original_slug = ws["slug"]

    resp = client.put(
        f"/api/admin/workspaces/{ws['id']}",
        json={"name": "renamed-name"},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "renamed-name"
    assert resp.json()["slug"] == original_slug

    # The old name's slug stays reserved, so a new workspace cannot claim it.
    conflict = client.post("/api/admin/workspaces", json={"name": "original-name"})
    assert conflict.status_code == 409


def test_cannot_delete_last_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    default = get_workspace(client, "default")
    resp = client.delete(f"/api/admin/workspaces/{default['id']}")
    assert resp.status_code == 400


def test_duplicate_name_conflict(client: TestClient) -> None:
    bootstrap_and_login(client)
    create_workspace(client, "unique")
    resp = client.post("/api/admin/workspaces", json={"name": "unique"})
    assert resp.status_code == 409
