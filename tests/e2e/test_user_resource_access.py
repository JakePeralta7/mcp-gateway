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


def _create_mcp_with_env(
    client: TestClient, name: str, ws_id: int, catalog_key: str, env: dict[str, str]
) -> dict:
    resp = client.post(
        "/api/admin/mcps",
        json={
            "name": name,
            "catalog_key": catalog_key,
            "workspace_id": ws_id,
            # Never launch a container: these tests only inspect the API.
            "enabled": False,
            "env": env,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_member_mcp_view_redacts_all_env_values_and_headers(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "redact-ws")
    user = add_workspace_member(client, ws["id"], "redact-reader", role="member")

    # Declared secret + declared plain + undeclared key, on a stdio catalog.
    forgejo = _create_mcp_with_env(
        client,
        "redact-forgejo",
        ws["id"],
        "forgejo",
        {
            "FORGEJO_URL": "https://forgejo.example.internal",
            "FORGEJO_ACCESS_TOKEN": "member-secret-token-value",
            "EXTRA_UNDECLARED": "extra-plaintext-value",
        },
    )
    # Declared secret + plain values on an http catalog (headers in the spec).
    poznote = _create_mcp_with_env(
        client,
        "redact-poznote",
        ws["id"],
        "poznote",
        {
            "POZNOTE_API_URL": "https://notes.example.internal/api/v1",
            "POZNOTE_MCP_AUTH_TOKEN": "poznote-token-value",
            "POZNOTE_USER_ID": "7",
        },
    )

    # Admin view unchanged: declared secrets stripped, everything else visible.
    admin_forgejo = client.get(f"/api/admin/mcps/{forgejo['id']}").json()
    admin_env = admin_forgejo["container"]["env"]
    assert admin_env["FORGEJO_URL"] == "https://forgejo.example.internal"
    assert admin_env["EXTRA_UNDECLARED"] == "extra-plaintext-value"
    assert "FORGEJO_ACCESS_TOKEN" not in admin_env
    assert admin_forgejo["redacted_env"] == ["FORGEJO_ACCESS_TOKEN"]

    admin_poznote = client.get(f"/api/admin/mcps/{poznote['id']}").json()
    assert admin_poznote["container"]["env"]["POZNOTE_API_URL"] == (
        "https://notes.example.internal/api/v1"
    )
    assert "POZNOTE_MCP_AUTH_TOKEN" not in admin_poznote["container"]["env"]
    # Http headers are stripped from every view: a header may be a literal
    # credential rather than an ${ENV} template.
    assert admin_poznote["container"]["http"]["headers"] == {}

    with as_user(client, user["id"]):
        resp = client.get(f"/api/workspaces/{ws['id']}/mcps")
        assert resp.status_code == 200, resp.text
        # No plaintext launch-spec value reaches a plain member, declared or not.
        for value in (
            "member-secret-token-value",
            "https://forgejo.example.internal",
            "extra-plaintext-value",
            "poznote-token-value",
            "https://notes.example.internal/api/v1",
            "Bearer ${POZNOTE_MCP_AUTH_TOKEN}",
        ):
            assert value not in resp.text, value

        by_name = {m["name"]: m for m in resp.json()}
        member_forgejo = by_name["redact-forgejo"]
        assert member_forgejo["container"]["env"] == {}
        # Same masked shape as admin secrets: names only, now for every value
        # (including catalog defaults merged into the launch spec).
        assert member_forgejo["redacted_env"] == [
            "EXTRA_UNDECLARED",
            "FORGEJO_ACCESS_TOKEN",
            "FORGEJO_READ_ONLY",
            "FORGEJO_TIMEOUT",
            "FORGEJO_TLS_INSECURE",
            "FORGEJO_URL",
        ]

        member_poznote = by_name["redact-poznote"]
        assert member_poznote["container"]["env"] == {}
        assert member_poznote["container"]["http"]["headers"] == {}
        assert member_poznote["redacted_env"] == [
            "POZNOTE_API_URL",
            "POZNOTE_MCP_AUTH_TOKEN",
            "POZNOTE_USER_ID",
        ]


def test_member_agent_view_redacts_other_users_guids(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "guid-ws")
    owner = add_workspace_member(client, ws["id"], "guid-owner", role="member")
    reader = add_workspace_member(client, ws["id"], "guid-reader", role="member")

    def create_owned(name: str, owner_user_id: int) -> dict:
        resp = client.post(
            "/api/admin/agents",
            json={
                "name": name,
                "workspace_id": ws["id"],
                "policy_ids": [],
                "owner_user_id": owner_user_id,
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    own_agent = create_owned("reader-agent", reader["id"])
    other_agent = create_owned("owner-agent", owner["id"])
    unowned_agent = create_agent(client, "unowned-agent", [], ws["id"])
    assert own_agent["guid"] and other_agent["guid"] and unowned_agent["guid"]

    with as_user(client, reader["id"]):
        resp = client.get(f"/api/workspaces/{ws['id']}/agents")
        assert resp.status_code == 200, resp.text
        # The list itself stays shared; only credential-bearing URLs are scoped.
        assert {a["name"] for a in resp.json()} == {
            "reader-agent",
            "owner-agent",
            "unowned-agent",
        }
        assert other_agent["guid"] not in resp.text
        assert unowned_agent["guid"] not in resp.text

        by_name = {a["name"]: a for a in resp.json()}
        assert by_name["reader-agent"]["guid"] == own_agent["guid"]
        assert by_name["reader-agent"]["mcp_url"].endswith(f"/mcp/{own_agent['guid']}")
        for name in ("owner-agent", "unowned-agent"):
            assert by_name[name]["guid"] is None
            assert by_name[name]["mcp_url"] is None

        # The owner-scoped endpoint is unchanged: own GUIDs stay available.
        mine = client.get("/api/user/agents", params={"workspace_id": ws["id"]})
        assert mine.status_code == 200, mine.text
        assert [a["guid"] for a in mine.json()] == [own_agent["guid"]]

    with as_user(client, owner["id"]):
        rows = client.get(f"/api/workspaces/{ws['id']}/agents").json()
        by_name = {a["name"]: a for a in rows}
        assert by_name["owner-agent"]["guid"] == other_agent["guid"]
        assert by_name["reader-agent"]["guid"] is None
        assert by_name["reader-agent"]["mcp_url"] is None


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
