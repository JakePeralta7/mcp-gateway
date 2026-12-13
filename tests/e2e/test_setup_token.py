"""E2E: DB-backed setup-token gate on first-admin bootstrap + operator CLI."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    STRONG_PASSWORD,
    audit_rows_from_clickhouse,
    bootstrap_and_login,
    read_setup_state,
    seed_setup_token,
)

WRONG_TOKEN = "not-the-setup-token"


def _bootstrap_payload(
    *, password: str = STRONG_PASSWORD, token: str | None = WRONG_TOKEN
) -> dict:
    payload: dict = {"username": "root-admin", "password": password}
    if token is not None:
        payload["setup_token"] = token
    return payload


def test_bootstrap_without_token_is_403_and_attempt_persists(client: TestClient) -> None:
    resp = client.post("/api/admin/bootstrap", json=_bootstrap_payload(token=None))
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == "invalid_setup_token"

    # The lifespan minted a token row; the failed attempt must have been
    # committed (not rolled back with the 403 raise).
    token_hash, attempts = read_setup_state()  # type: ignore[misc]
    assert token_hash is not None
    assert attempts == 1


def test_bootstrap_wrong_token_is_403_and_counts_attempts(client: TestClient) -> None:
    token = seed_setup_token()
    for expected_attempts in (1, 2):
        resp = client.post("/api/admin/bootstrap", json=_bootstrap_payload())
        assert resp.status_code == 403, resp.text
        resp_state = read_setup_state()
        assert resp_state is not None
        assert resp_state[1] == expected_attempts
        assert resp_state[0] is not None  # live hash untouched below budget
    assert read_setup_state() is not None
    # The correct token still works under budget (covered fully below).
    resp = client.post(
        "/api/admin/bootstrap", json=_bootstrap_payload(token=token)
    )
    assert resp.status_code == 201, resp.text


def test_correct_token_bootstraps_clears_state_and_issues_session(
    client: TestClient,
) -> None:
    token = seed_setup_token()
    failed = client.post("/api/admin/bootstrap", json=_bootstrap_payload())
    assert failed.status_code == 403, failed.text

    resp = client.post(
        "/api/admin/bootstrap", json=_bootstrap_payload(token=token)
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["username"] == "root-admin"

    # Token spent atomically with the claim.
    assert read_setup_state() == (None, 0)
    # Session issued by bootstrap is live.
    me = client.get("/api/me")
    assert me.status_code == 200, me.text
    assert me.json()["username"] == "root-admin"
    # Status shape flips token_required off with needs_bootstrap.
    status = client.get("/api/admin/bootstrap-status").json()
    assert status["token_required"] is False


def test_budget_exhaustion_clears_hash(client: TestClient) -> None:
    token = seed_setup_token(attempts=9)
    resp = client.post("/api/admin/bootstrap", json=_bootstrap_payload())
    assert resp.status_code == 403, resp.text
    assert read_setup_state() == (None, 10)

    # The previously correct token is now dead (hash cleared; a restart
    # re-mints a fresh one).
    resp = client.post(
        "/api/admin/bootstrap", json=_bootstrap_payload(token=token)
    )
    assert resp.status_code == 403, resp.text


def test_second_bootstrap_is_409(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.post(
        "/api/admin/bootstrap", json=_bootstrap_payload(token=WRONG_TOKEN)
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == "already_bootstrapped"


def test_short_password_rejected_at_bootstrap(client: TestClient) -> None:
    token = seed_setup_token()
    resp = client.post(
        "/api/admin/bootstrap",
        json=_bootstrap_payload(password="correct-horse1", token=token),
    )
    assert resp.status_code == 422, resp.text
    # Schema rejection happens before the handler: no attempt spent, no admin.
    assert read_setup_state() is not None and read_setup_state()[1] == 0  # type: ignore[index]
    assert client.get("/api/admin/bootstrap-status").json()["needs_bootstrap"] is True


def test_blocklisted_password_rejected_at_bootstrap(client: TestClient) -> None:
    token = seed_setup_token()
    resp = client.post(
        "/api/admin/bootstrap",
        json=_bootstrap_payload(password="password123456789", token=token),
    )
    assert resp.status_code == 422, resp.text
    assert client.get("/api/admin/bootstrap-status").json()["needs_bootstrap"] is True


def test_login_unaffected_by_password_policy(client: TestClient) -> None:
    from mcp_gateway.auth.passwords import hash_password
    from mcp_gateway.db.models import AdminUser
    from mcp_gateway.db.session import session_factory

    async def _seed_legacy_admin() -> None:
        assert session_factory is not None
        async with session_factory() as db:
            db.add(
                AdminUser(
                    username="legacy-admin",
                    password_hash=hash_password("password123456789"),
                )
            )
            await db.commit()

    asyncio.run(_seed_legacy_admin())

    resp = client.post(
        "/api/auth/login",
        json={"login": "legacy-admin", "password": "password123456789"},
    )
    assert resp.status_code == 204, resp.text


async def _service_attempt(token: str | None) -> None:
    from mcp_gateway.auth.bootstrap import create_first_admin
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None
    async with session_factory() as db:
        await create_first_admin(
            db,
            username="root-admin",
            password=STRONG_PASSWORD,
            setup_token=token,
        )


def test_attempt_budget_spends_down_at_service_level(fresh_db) -> None:
    """Ten wrong presentations exhaust the budget despite each raising."""
    from mcp_gateway.auth.bootstrap import (
        SETUP_TOKEN_MAX_ATTEMPTS,
        InvalidSetupTokenError,
    )

    token = seed_setup_token()

    async def run() -> None:
        for _ in range(SETUP_TOKEN_MAX_ATTEMPTS):
            with pytest.raises(InvalidSetupTokenError):
                await _service_attempt(token=WRONG_TOKEN)

    asyncio.run(run())
    assert read_setup_state() == (None, SETUP_TOKEN_MAX_ATTEMPTS)

    # The previously correct token is dead too (hash cleared at the budget);
    # the counter keeps spending against the dead token until a re-mint
    # resets it.
    with pytest.raises(InvalidSetupTokenError):
        asyncio.run(_service_attempt(token))
    assert read_setup_state() == (None, SETUP_TOKEN_MAX_ATTEMPTS + 1)


def test_mint_rotates_on_every_startup_and_logs_once_per_mint(fresh_db, caplog) -> None:
    """Per-boot rotation: a second mint replaces the hash, resets attempts,
    and logs its own plaintext exactly once (previous semantics minted only
    on a null hash and never re-minted over a live token)."""
    from mcp_gateway.auth.bootstrap import (
        SETUP_STATE_ID,
        ensure_setup_token_minted,
        hash_setup_token,
    )
    from mcp_gateway.db.models import SetupState
    from mcp_gateway.db.session import session_factory

    async def run() -> tuple[str | None, str | None]:
        assert session_factory is not None
        async with session_factory() as db:
            first = await ensure_setup_token_minted(db)
        # Simulate failed attempts against the first token before the
        # simulated restart, so the reset is observable.
        async with session_factory() as db:
            state = await db.get(SetupState, SETUP_STATE_ID)
            assert state is not None
            state.attempts = 3
            await db.commit()
        async with session_factory() as db:
            second = await ensure_setup_token_minted(db)
        return first, second

    with caplog.at_level(logging.WARNING, logger="mcp_gateway.auth.bootstrap"):
        first, second = asyncio.run(run())

    assert first is not None and len(first) >= 32
    assert second is not None and len(second) >= 32
    assert second != first
    token_lines = [r for r in caplog.records if "setup_token=" in r.getMessage()]
    assert len(token_lines) == 2
    assert f"setup_token={first}" in token_lines[0].getMessage()
    assert f"setup_token={second}" in token_lines[1].getMessage()
    # Hash replaced and attempts reset by the rotation.
    assert read_setup_state() == (hash_setup_token(second), 0)


def test_restart_rotation_invalidates_old_token(client: TestClient) -> None:
    """Mint → mint again (simulated restart): the old token is 403-counted,
    the new token bootstraps."""
    from mcp_gateway.auth.bootstrap import (
        ensure_setup_token_minted,
        hash_setup_token,
    )
    from mcp_gateway.db.session import session_factory

    old_token = seed_setup_token(attempts=0)

    async def _rotate() -> str | None:
        assert session_factory is not None
        async with session_factory() as db:
            return await ensure_setup_token_minted(db)

    new_token = asyncio.run(_rotate())
    assert new_token is not None and new_token != old_token
    assert read_setup_state() == (hash_setup_token(new_token), 0)

    # Old (previous-boot) token: rejected and the attempt is counted.
    resp = client.post(
        "/api/admin/bootstrap", json=_bootstrap_payload(token=old_token)
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == "invalid_setup_token"
    state = read_setup_state()
    assert state is not None
    assert state == (hash_setup_token(new_token), 1)

    # New (latest-boot) token works and spends the state atomically.
    resp = client.post(
        "/api/admin/bootstrap", json=_bootstrap_payload(token=new_token)
    )
    assert resp.status_code == 201, resp.text
    assert read_setup_state() == (None, 0)


def test_mint_re_mints_after_exhaustion_and_never_after_admin(fresh_db) -> None:
    from mcp_gateway.auth.bootstrap import (
        SETUP_STATE_ID,
        create_first_admin,
        ensure_setup_token_minted,
    )
    from mcp_gateway.db.models import SetupState
    from mcp_gateway.db.session import session_factory

    # The exhausted shape: budget spent, live hash cleared.
    async def _seed_exhausted() -> None:
        assert session_factory is not None
        async with session_factory() as db:
            db.add(SetupState(id=SETUP_STATE_ID, token_hash=None, attempts=10))
            await db.commit()

    asyncio.run(_seed_exhausted())

    async def run() -> tuple[str | None, str | None]:
        assert session_factory is not None
        async with session_factory() as db:
            minted = await ensure_setup_token_minted(db)
        assert minted is not None
        async with session_factory() as db:
            await create_first_admin(
                db, username="root-admin", password=STRONG_PASSWORD, setup_token=minted
            )
        async with session_factory() as db:
            after_admin = await ensure_setup_token_minted(db)
        return minted, after_admin

    minted, after_admin = asyncio.run(run())
    assert minted is not None
    assert read_setup_state() == (None, 0)
    assert after_admin is None


def test_cli_create_admin_and_refusal(fresh_db) -> None:
    from mcp_gateway.cli import main

    rc = main(
        ["create-admin", "--username", "cli-admin", "--password", STRONG_PASSWORD]
    )
    assert rc == 0

    from mcp_gateway.auth.passwords import verify_password
    from mcp_gateway.db.models import AdminUser
    from mcp_gateway.db.session import session_factory

    async def _read_admin() -> str:
        assert session_factory is not None
        async with session_factory() as db:
            from sqlalchemy import select

            user = (
                await db.execute(select(AdminUser).where(AdminUser.username == "cli-admin"))
            ).scalar_one()
            assert verify_password(user.password_hash, STRONG_PASSWORD)
            return user.username

    assert asyncio.run(_read_admin()) == "cli-admin"

    # Refuses when an admin already exists (and creates nothing new).
    rc = main(
        ["create-admin", "--username", "second-admin", "--password", STRONG_PASSWORD]
    )
    assert rc == 1

    # The creation was audited as a system bootstrap with method=cli.
    deadline = time.time() + 10
    operations: list[str] = []
    while time.time() < deadline:
        operations = [op for op, _, _ in audit_rows_from_clickhouse()]
        if "admin_bootstrapped" in operations:
            break
        time.sleep(0.5)
    assert "admin_bootstrapped" in operations


def _admin_count() -> int:
    from sqlalchemy import func, select

    from mcp_gateway.db.models import AdminUser
    from mcp_gateway.db.session import session_factory

    async def _count() -> int:
        assert session_factory is not None
        async with session_factory() as db:
            return int((await db.execute(select(func.count(AdminUser.id)))).scalar_one())

    return asyncio.run(_count())


def test_cli_rejects_blocklisted_password(fresh_db) -> None:
    from mcp_gateway.cli import main

    rc = main(
        ["create-admin", "--username", "cli-admin", "--password", "password123456789"]
    )
    assert rc == 2
    assert _admin_count() == 0
