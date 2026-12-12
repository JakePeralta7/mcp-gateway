"""E2E: read-only, workspace-scoped resource access for OIDC users."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    add_workspace_member,
    as_user,
    bootstrap_and_login,
    create_agent,
    create_mcp,
    create_oidc_user,
    create_policy,
    create_workspace,
)


def test_member_can_read_all_workspace_resources(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "read-ws")
    user = add_workspace_member(client, ws["id"], "reader", role="member")
    create_mcp(client, "read-mcp", ws["id"], enabled=False)
    policy = create_policy(client, "read-policy", [], ws["id"])
    agent = create_agent(client, "read-agent", [policy["id"]], ws["id"])

    base = f"/api/workspaces/{ws['id']}"
    # The bootstrap admin can use the same user-scoped read endpoints.
    for path in ("/mcp-catalog", "/mcps", "/agents", "/policies", "/cache/stats", "/audit"):
        resp = client.get(f"{base}{path}")
        assert resp.status_code == 200, f"{path}: {resp.text}"

    with as_user(client, user["id"]):
        catalog = client.get(f"{base}/mcp-catalog")
        assert catalog.status_code == 200
        assert any(entry["key"] == "everything" for entry in catalog.json())

        mcps = client.get(f"{base}/mcps")
        assert mcps.status_code == 200
        assert [m["name"] for m in mcps.json()] == ["read-mcp"]

        agents = client.get(f"{base}/agents")
        assert agents.status_code == 200
        row = agents.json()[0]
        assert row["id"] == agent["id"]
        assert "api_key" not in row  # plaintext keys are never exposed

        policies = client.get(f"{base}/policies")
        assert policies.status_code == 200
        assert [p["name"] for p in policies.json()] == ["read-policy"]

        cache = client.get(f"{base}/cache/stats")
        assert cache.status_code == 200
        assert "entries" in cache.json()

        audit = client.get(f"{base}/audit", params={"limit": 100})
        assert audit.status_code == 200
        assert audit.json()["total"] > 0
        assert all(item["workspace_id"] == ws["id"] for item in audit.json()["items"])


def test_non_member_cannot_read_workspace_resources(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "forbidden-ws")
    # The user is deliberately not a member of ``ws``.
    user = create_oidc_user(client, "outsider")
    base = f"/api/workspaces/{ws['id']}"

    with as_user(client, user["id"]):
        for path in ("/mcp-catalog", "/mcps", "/agents", "/policies", "/cache/stats", "/audit"):
            resp = client.get(f"{base}{path}")
            assert resp.status_code == 403, f"{path}: {resp.text}"


def test_user_audit_is_hard_scoped_to_path_workspace(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws_a = create_workspace(client, "audit-scope-a")
    ws_b = create_workspace(client, "audit-scope-b")
    user = add_workspace_member(client, ws_a["id"], "scope-user", role="member")
    # Rows in the other workspace are created by the same admin session.
    create_mcp(client, "other-ws-mcp", ws_b["id"], enabled=False)

    with as_user(client, user["id"]):
        resp = client.get(
            f"/api/workspaces/{ws_a['id']}/audit",
            params={"limit": 200, "workspace_id": ws_b["id"]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] > 0
        assert all(item["workspace_id"] == ws_a["id"] for item in data["items"])
