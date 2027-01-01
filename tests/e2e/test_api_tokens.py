"""E2E: API tokens -- bearer auth, scopes, forbidden families, CSRF, management.

Requires the real Postgres + ClickHouse stack (and Docker for the app fixture),
like every tests/e2e module.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    bootstrap_and_login,
    create_oidc_user,
    login_oidc_user,
)

BEARER = "Authorization"


def _headers(token: str) -> dict[str, str]:
    return {BEARER: f"Bearer {token}"}


def _mint(
    client: TestClient,
    *,
    name: str = "ci",
    scopes: list[str] | None = None,
    expires_at: str | None = None,
) -> dict:
    body: dict = {"name": name}
    if scopes is not None:
        body["scopes"] = scopes
    if expires_at is not None:
        body["expires_at"] = expires_at
    response = client.post("/api/auth/tokens", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _mutate_token(client: TestClient, token_id: int, **values) -> None:
    """Direct DB mutation for expiry/disable scenarios (no sleeping)."""

    async def _run() -> None:
        from app.db.models import ApiToken
        from app.db.session import session_factory

        assert session_factory is not None
        async with session_factory() as db:
            row = await db.get(ApiToken, token_id)
            assert row is not None
            for key, value in values.items():
                setattr(row, key, value)
            await db.commit()

    asyncio.run(_run())


def _last_used(token_id: int):
    async def _read():
        from app.db.models import ApiToken
        from app.db.session import session_factory

        assert session_factory is not None
        async with session_factory() as db:
            row = await db.get(ApiToken, token_id)
            assert row is not None
            return row.last_used_at

    return asyncio.run(_read())


def test_create_list_revoke_and_one_time_plaintext(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _mint(client, scopes=["read", "write"])
    assert created["token"].startswith("mcpapi_")
    assert created["prefix"].startswith("mcpapi_")
    assert created["owner_type"] == "admin"
    assert created["scopes"] == ["read", "write"]

    listed = client.get("/api/auth/tokens").json()
    assert [item["id"] for item in listed] == [created["id"]]
    assert "token" not in listed[0]

    assert client.delete(f"/api/auth/tokens/{created['id']}").status_code == 204
    # Idempotent revocation.
    assert client.delete(f"/api/auth/tokens/{created['id']}").status_code == 204
    # Revoked token is the uniform 401 and never falls back to the cookie.
    response = client.get("/api/health", headers=_headers(created["token"]))
    assert response.status_code == 401


def test_read_scope_reads_but_cannot_write(client: TestClient) -> None:
    bootstrap_and_login(client)
    token = _mint(client, scopes=["read"])["token"]
    assert client.get("/api/health", headers=_headers(token)).status_code == 200
    response = client.post(
        "/api/workspaces", json={"name": "scope-denied"}, headers=_headers(token)
    )
    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def test_write_scope_can_write(client: TestClient) -> None:
    bootstrap_and_login(client)
    token = _mint(client, scopes=["write"])["token"]
    response = client.post(
        "/api/admin/workspaces", json={"name": "token-ws"}, headers=_headers(token)
    )
    assert response.status_code == 201, response.text


def test_invalid_bearer_never_falls_back_to_the_session_cookie(client: TestClient) -> None:
    bootstrap_and_login(client)
    response = client.get("/api/health", headers=_headers("not-a-real-token"))
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


def test_token_cannot_manage_tokens_or_reach_config(client: TestClient) -> None:
    bootstrap_and_login(client)
    token = _mint(client)["token"]
    headers = _headers(token)
    assert client.get("/api/auth/tokens", headers=headers).status_code == 403
    assert client.post("/api/auth/tokens", json={"name": "x"}, headers=headers).status_code == 403
    assert client.delete("/api/auth/tokens/1", headers=headers).status_code == 403
    assert client.get("/api/admin/config", headers=headers).status_code == 403
    assert client.get("/api/admin/settings", headers=headers).status_code == 403
    audit_query = client.post("/api/admin/audit/query", json={"query": "SELECT 1"}, headers=headers)
    assert audit_query.status_code == 403


def test_user_token_is_split_from_the_admin_surface(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "token-owner")
    login_oidc_user(client, user["id"])
    created = _mint(client, name="user-token")
    assert created["owner_type"] == "user"
    headers = _headers(created["token"])
    assert client.get("/api/admin/workspaces", headers=headers).status_code == 403
    assert client.get("/api/workspaces", headers=headers).status_code == 200


def test_v1_alias_preserves_session_behavior(client: TestClient) -> None:
    bootstrap_and_login(client)
    assert client.get("/api/v1/me").json() == client.get("/api/me").json()
    assert (
        client.get("/api/v1/admin/workspaces").json() == client.get("/api/admin/workspaces").json()
    )


def test_admin_token_and_v1_alias(client: TestClient) -> None:
    bootstrap_and_login(client)
    token = _mint(client)["token"]
    headers = _headers(token)
    assert client.get("/api/admin/workspaces", headers=headers).status_code == 200
    versioned = client.get("/api/v1/admin/workspaces", headers=headers)
    assert versioned.status_code == 200
    assert versioned.json() == client.get("/api/admin/workspaces", headers=headers).json()
    assert client.get("/api/v1/health", headers=headers).status_code == 200


def test_csrf_waived_only_for_a_valid_bearer(client: TestClient) -> None:
    bootstrap_and_login(client)
    token = _mint(client, scopes=["read", "write"])["token"]
    hooks = client.event_hooks
    client.event_hooks = {"request": []}
    try:
        # Valid bearer + session cookie: CSRF is waived after DB validation.
        waived = client.post(
            "/api/admin/workspaces", json={"name": "csrf-waived"}, headers=_headers(token)
        )
        assert waived.status_code == 201, waived.text
        # Invalid bearer + session cookie: no waiver, no fallback.
        blocked = client.post(
            "/api/workspaces",
            json={"name": "csrf-blocked"},
            headers=_headers("bogus"),
        )
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "csrf_invalid"
        # A valid bearer on token management is refused before CSRF.
        forbidden = client.post("/api/auth/tokens", json={"name": "x"}, headers=_headers(token))
        assert forbidden.status_code == 403
        assert forbidden.json()["code"] == "scope_forbidden"
    finally:
        client.event_hooks = hooks


def test_expired_token_rejected(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _mint(client)
    _mutate_token(client, created["id"], expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert client.get("/api/health", headers=_headers(created["token"])).status_code == 401


def test_disabled_user_owner_rejected(client: TestClient) -> None:
    bootstrap_and_login(client)
    user = create_oidc_user(client, "disabled-owner")
    login_oidc_user(client, user["id"])
    created = _mint(client, name="disabled-owner-token")

    async def _disable() -> None:
        from app.db.models import User
        from app.db.session import session_factory

        assert session_factory is not None
        async with session_factory() as db:
            row = await db.get(User, user["id"])
            assert row is not None
            row.enabled = False
            await db.commit()

    asyncio.run(_disable())
    assert client.get("/api/workspaces", headers=_headers(created["token"])).status_code == 401


def test_last_used_at_is_throttled(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _mint(client)
    headers = _headers(created["token"])
    assert client.get("/api/health", headers=headers).status_code == 200
    first = _last_used(created["id"])
    assert first is not None
    assert client.get("/api/health", headers=headers).status_code == 200
    assert _last_used(created["id"]) == first


def test_rotation_revokes_the_old_token(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _mint(client)
    rotated = client.post(f"/api/auth/tokens/{created['id']}/rotate")
    assert rotated.status_code == 200, rotated.text
    replacement = rotated.json()
    assert replacement["token"] != created["token"]
    assert replacement["id"] != created["id"]
    assert client.get("/api/health", headers=_headers(created["token"])).status_code == 401
    assert client.get("/api/health", headers=_headers(replacement["token"])).status_code == 200


def test_expiry_bounds_are_validated(client: TestClient) -> None:
    bootstrap_and_login(client)
    now = datetime.now(UTC)
    too_far = client.post(
        "/api/auth/tokens",
        json={"name": "too-far", "expires_at": (now + timedelta(days=366)).isoformat()},
    )
    assert too_far.status_code == 422
    past = client.post(
        "/api/auth/tokens",
        json={"name": "past", "expires_at": (now - timedelta(minutes=1)).isoformat()},
    )
    assert past.status_code == 422
    naive = client.post(
        "/api/auth/tokens",
        json={"name": "naive", "expires_at": "2030-01-01T00:00:00"},
    )
    assert naive.status_code == 422


def test_cross_owner_token_is_404(client: TestClient) -> None:
    bootstrap_and_login(client)
    created = _mint(client)
    other = create_oidc_user(client, "other-owner")
    login_oidc_user(client, other["id"])
    assert client.delete(f"/api/auth/tokens/{created['id']}").status_code == 404
    assert client.post(f"/api/auth/tokens/{created['id']}/rotate").status_code == 404
