"""First-run setup wizard and atomic bootstrap tests."""

from __future__ import annotations

import threading

from fastapi.testclient import TestClient


def test_bootstrap_status_starts_unfinished(client: TestClient) -> None:
    status = client.get("/api/admin/bootstrap-status").json()
    assert status["needs_bootstrap"] is True
    assert status["setup_completed"] is False

    setup = client.get("/api/setup/status").json()
    assert setup["needs_admin"] is True
    assert setup["setup_completed"] is False


def test_bootstrap_is_atomic_and_issues_session(client: TestClient) -> None:
    results: list[int] = []
    barrier = threading.Barrier(2)

    def attempt(username: str) -> None:
        barrier.wait()
        resp = client.post(
            "/api/admin/bootstrap",
            json={"username": username, "password": "strong-password"},
        )
        results.append(resp.status_code)

    threads = [threading.Thread(target=attempt, args=(name,)) for name in ("admin1", "admin2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == [201, 409]

    status = client.get("/api/admin/bootstrap-status").json()
    assert status["needs_bootstrap"] is False
    # The successful bootstrap issued a session cookie, so /api/me works.
    assert client.get("/api/me").status_code == 200


def test_complete_setup_requires_a_body(client: TestClient) -> None:
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)
    resp = client.post("/api/setup/complete")
    assert resp.status_code == 422, resp.text


def test_complete_setup_requires_config_and_marks_complete(client: TestClient) -> None:
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)

    # Default mode is api_key, so no additional config is required.
    revision = client.get("/api/admin/config").json()["revision"]
    resp = client.post("/api/setup/complete", json={"expected_revision": revision})
    assert resp.status_code == 200, resp.text

    status = client.get("/api/setup/status").json()
    assert status["needs_admin"] is False
    assert status["setup_completed"] is True

    # A second completion with a stale revision must be rejected.
    stale = client.post("/api/setup/complete", json={"expected_revision": revision})
    assert stale.status_code == 409, stale.text


def test_incomplete_oauth2_config_is_rejected_everywhere(client: TestClient) -> None:
    from tests.e2e.conftest import bootstrap_and_login

    bootstrap_and_login(client)
    revision = client.get("/api/admin/config").json()["revision"]
    resp = client.put(
        "/api/admin/config",
        json={"changes": {"agent_auth_mode": "oauth2"}, "expected_revision": revision},
    )
    assert resp.status_code == 400, resp.text
    assert client.get("/api/admin/config").json()["revision"] == revision

    # Setup completion is also guarded if a snapshot is already invalid.
    from mcp_gateway.config_store import ConfigError, ConfigStore

    store = ConfigStore.instance()
    store._values["agent_auth_mode"] = "oauth2"  # simulate a legacy/invalid DB row
    try:
        store.validate_current()
    except ConfigError as exc:
        assert "oidc_issuer_url" in str(exc)
    else:
        raise AssertionError("invalid oauth2 snapshot should be rejected")
    store._values["agent_auth_mode"] = "api_key"
