"""First-run setup wizard and atomic bootstrap tests."""

from __future__ import annotations

import threading

from fastapi.testclient import TestClient


def test_bootstrap_status_starts_unfinished(client: TestClient) -> None:
    status = client.get("/api/admin/bootstrap-status").json()
    assert status["needs_bootstrap"] is True
    assert status["setup_completed"] is False
    assert status["token_required"] is True

    setup = client.get("/api/setup/status").json()
    assert setup["needs_admin"] is True
    assert setup["setup_completed"] is False


def test_bootstrap_is_atomic_and_issues_session(client: TestClient) -> None:
    from tests.e2e.conftest import seed_setup_token

    token = seed_setup_token()
    results: list[int] = []
    barrier = threading.Barrier(2)

    def attempt(username: str) -> None:
        barrier.wait()
        resp = client.post(
            "/api/admin/bootstrap",
            json={
                "username": username,
                "password": "correct-horse-battery",
                "setup_token": token,
            },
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
    assert status["token_required"] is False
    # The successful bootstrap issued a session cookie, so /api/me works.
    assert client.get("/api/me").status_code == 200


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
