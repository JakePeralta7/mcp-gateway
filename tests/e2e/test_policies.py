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

    resp = client.get(f"/api/admin/policies/{policy['id']}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "test-policy"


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

    # The dedicated permissions sub-resource replaces them again.
    resp = client.put(
        f"/api/admin/policies/{policy['id']}/permissions",
        json=[{"mcp_id": mcp["id"], "tool_name": "echo"}],
    )
    assert resp.status_code == 200
    assert resp.json()["permissions"][0]["tool_name"] == "echo"


def test_mixed_hitl_permissions_round_trip_on_update(client: TestClient) -> None:
    """Per-tool HITL flags must not be flattened when a policy is edited."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "hitl-mixed-ws")
    mcp = create_mcp(client, "hitl-mixed-mcp", ws["id"])
    permissions = [
        {"mcp_id": mcp["id"], "tool_name": "echo", "requires_hitl": True},
        {"mcp_id": mcp["id"], "tool_name": "add", "requires_hitl": False},
    ]
    webhook = {"hitl_webhook_url": "https://approver.example/hook"}
    created = client.post(
        "/api/admin/policies",
        json={
            "name": "hitl-mixed",
            "workspace_id": ws["id"],
            "permissions": permissions,
            **webhook,
        },
    )
    assert created.status_code == 201, created.text

    resp = client.put(
        f"/api/admin/policies/{created.json()['id']}",
        json={
            "name": "hitl-mixed",
            "workspace_id": ws["id"],
            "permissions": permissions,
            **webhook,
        },
    )
    assert resp.status_code == 200, resp.text
    hitl = {p["tool_name"]: p["requires_hitl"] for p in resp.json()["permissions"]}
    assert hitl == {"echo": True, "add": False}


def test_create_policy_hitl_without_webhook_accepted(client: TestClient) -> None:
    """D5: requires_hitl without a webhook degrades to confirm=true at call time."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "hitl-nopw-ws")
    mcp = create_mcp(client, "hitl-nopw-mcp", ws["id"])

    resp = client.post(
        "/api/admin/policies",
        json={
            "name": "hitl-nopw",
            "workspace_id": ws["id"],
            "permissions": [{"mcp_id": mcp["id"], "tool_name": "echo", "requires_hitl": True}],
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["permissions"][0]["requires_hitl"] is True

    # Wildcard (whole-MCP) HITL permissions are accepted the same way on a
    # non-high-privilege MCP (the everything catalog entry).
    resp = client.post(
        "/api/admin/policies",
        json={
            "name": "hitl-nopw-wild",
            "workspace_id": ws["id"],
            "permissions": [{"mcp_id": mcp["id"], "tool_name": None, "requires_hitl": True}],
        },
    )
    assert resp.status_code == 201, resp.text


def test_update_policy_hitl_without_webhook_accepted(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "hitl-upd-ws")
    mcp = create_mcp(client, "hitl-upd-mcp", ws["id"])
    hitl_perm = {"mcp_id": mcp["id"], "tool_name": "echo", "requires_hitl": True}

    created = client.post(
        "/api/admin/policies",
        json={
            "name": "hitl-upd",
            "workspace_id": ws["id"],
            "permissions": [hitl_perm],
            "hitl_webhook_url": "https://approver.example/hook",
        },
    )
    assert created.status_code == 201, created.text

    # Dropping the webhook while HITL permissions remain is accepted under
    # D5 (calls then require confirm=true instead of a human decision).
    resp = client.put(
        f"/api/admin/policies/{created.json()['id']}",
        json={
            "name": "hitl-upd",
            "workspace_id": ws["id"],
            "permissions": [hitl_perm],
        },
    )
    assert resp.status_code == 200, resp.text

    # The permissions sub-resource likewise accepts HITL rows against a
    # webhook-less policy.
    plain = create_policy(client, "hitl-upd-plain", [], ws["id"])
    resp = client.put(
        f"/api/admin/policies/{plain['id']}/permissions",
        json=[hitl_perm],
    )
    assert resp.status_code == 200, resp.text

    # Reads of pre-existing webhook-less HITL policies are unaffected: the
    # stored row still loads and lists normally.
    resp = client.get(f"/api/admin/policies/{plain['id']}")
    assert resp.status_code == 200, resp.text


def test_delete_policy(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "del-pol-ws")
    mcp = create_mcp(client, "del-pol-mcp", ws["id"])
    policy = create_policy(
        client, "del-pol", [{"mcp_id": mcp["id"], "tool_name": "echo"}], ws["id"]
    )
    resp = client.delete(f"/api/admin/policies/{policy['id']}")
    assert resp.status_code == 204


def test_policy_mutation_tail_order(client: TestClient, monkeypatch) -> None:
    """Pin the post-commit tail order of the shared policies helper.

    Canonical sites (here: create) run commit -> audit -> invalidate ->
    notify. The delete site keeps its pre-helper order exactly:
    commit -> invalidate -> notify -> audit. Recorded by replacing the
    three tail functions in the policies module with order-recording
    fakes; the HTTP handlers still run their real DB work.
    """
    bootstrap_and_login(client)
    ws = create_workspace(client, "tail-order-ws")
    mcp = create_mcp(client, "tail-order-mcp", ws["id"])

    calls: list[tuple[str, object]] = []

    async def fake_audit(*, operation: str, **kwargs: object) -> None:
        calls.append(("audit", operation))

    async def fake_invalidate(agent_ids: list[int]) -> None:
        calls.append(("invalidate", list(agent_ids)))

    async def fake_notify(db: object, agent_ids: list[int]) -> None:
        calls.append(("notify", list(agent_ids)))

    monkeypatch.setattr("mcp_gateway.api.policies.record_audit", fake_audit)
    monkeypatch.setattr(
        "mcp_gateway.api.policies.invalidate_grant_cache_for_agents", fake_invalidate
    )
    monkeypatch.setattr("mcp_gateway.api.policies.notify_grant_cache_invalidated", fake_notify)

    policy = create_policy(
        client,
        "tail-order",
        [{"mcp_id": mcp["id"], "tool_name": "echo"}],
        ws["id"],
    )
    assert calls == [("audit", "policy_created"), ("invalidate", []), ("notify", [])]

    calls.clear()
    resp = client.delete(f"/api/admin/policies/{policy['id']}")
    assert resp.status_code == 204
    assert calls == [("invalidate", []), ("notify", []), ("audit", "policy_deleted")]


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
