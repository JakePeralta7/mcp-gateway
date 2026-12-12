"""Security HTTP tests: rate limiting, request size, info disclosure, SSRF API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import bootstrap_and_login, get_workspace


@pytest.mark.security
def test_rate_limit_on_login_endpoint(client: TestClient) -> None:
    """Rate limiting blocks brute force on login and sends Retry-After."""
    bootstrap_and_login(client)

    responses = [
        client.post(
            "/api/auth/login",
            json={"login": "admin", "password": f"wrong_password_{i}"},
        )
        for i in range(8)
    ]

    rejected = [resp for resp in responses if resp.status_code == 429]
    codes = [resp.status_code for resp in responses]
    assert rejected, f"Expected at least one 429 response, got: {codes}"
    resp = rejected[0]
    assert resp.headers.get("Retry-After") is not None
    body = resp.json()
    assert body["error"] == "rate_limit_exceeded"


@pytest.mark.security
def test_oversized_body_returns_413(client: TestClient) -> None:
    """POST with body > max_size returns 413."""
    bootstrap_and_login(client)
    ws = get_workspace(client)
    huge_policy = {
        "name": "huge",
        "description": "x" * (60 * 1024 * 1024),
        "workspace_id": ws["id"],
        "permissions": [],
        "allowed_ips": [],
    }
    resp = client.post("/api/admin/policies", json=huge_policy)
    assert resp.status_code == 413
    body = resp.json()
    assert "error" in body
    assert body["error"] == "request_too_large"


@pytest.mark.security
def test_error_message_does_not_leak_policy_ids(client: TestClient) -> None:
    """Verify error messages don't leak policy IDs (info disclosure prevention)."""
    bootstrap_and_login(client)
    ws = get_workspace(client)

    resp = client.post(
        "/api/admin/agents",
        json={
            "name": "test_agent",
            "workspace_id": ws["id"],
            "policy_ids": [999, 1000, 1001],
            "enabled": True,
        },
    )

    assert resp.status_code == 400, f"Expected 400, got {resp.status_code}"
    error_detail = resp.json().get("detail", "")
    assert "not found" in error_detail.lower()
    assert "999" not in error_detail
    assert "1000" not in error_detail
    assert "1001" not in error_detail
    assert "one or more policies" in error_detail


@pytest.mark.security
def test_error_message_does_not_leak_mcp_ids(client: TestClient) -> None:
    """Verify permission error messages don't leak MCP IDs."""
    bootstrap_and_login(client)
    ws = get_workspace(client)

    resp = client.post(
        "/api/admin/policies",
        json={
            "name": "test_policy",
            "workspace_id": ws["id"],
            "permissions": [
                {"mcp_id": 999, "tool_name": "test_tool"},
                {"mcp_id": 1000, "tool_name": None},
            ],
            "allowed_ips": [],
        },
    )

    assert resp.status_code == 400, f"Expected 400, got {resp.status_code}"
    error_detail = resp.json().get("detail", "")
    assert "not found" in error_detail.lower() or "outside workspace" in error_detail
    assert "999" not in error_detail
    assert "1000" not in error_detail


@pytest.mark.security
def test_create_policy_with_bad_webhook_url_returns_400(client: TestClient) -> None:
    """POST /policies with SSRF-vulnerable webhook URL (literal reserved IP) returns 400."""
    bootstrap_and_login(client)
    ws = get_workspace(client)
    resp = client.post(
        "/api/admin/policies",
        json={
            "name": "bad_webhook_policy",
            "description": "",
            "workspace_id": ws["id"],
            "permissions": [],
            "allowed_ips": [],
            "hitl_webhook_url": "http://127.0.0.1:8000/hook",
        },
    )
    assert resp.status_code == 400
    body = resp.json()
    assert "detail" in body


@pytest.mark.security
def test_update_policy_with_bad_webhook_url_returns_400(client: TestClient) -> None:
    """PUT /policies/{id} with bad webhook URL returns 400."""
    bootstrap_and_login(client)
    ws = get_workspace(client)
    resp = client.post(
        "/api/admin/policies",
        json={
            "name": "valid_policy",
            "description": "",
            "workspace_id": ws["id"],
            "permissions": [],
            "allowed_ips": [],
            "agent_ids": [],
        },
    )
    assert resp.status_code == 201
    policy_id = resp.json()["id"]
    resp = client.put(
        f"/api/admin/policies/{policy_id}",
        json={
            "name": "valid_policy",
            "description": "",
            "workspace_id": ws["id"],
            "permissions": [],
            "allowed_ips": [],
            "agent_ids": [],
            "hitl_webhook_url": "http://192.168.1.1:9999/hook",
        },
    )
    assert resp.status_code == 400
