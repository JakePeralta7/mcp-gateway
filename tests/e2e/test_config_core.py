"""E2E coverage for the DB-backed configuration core."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from mcp_gateway.config import settings
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db.models import AppSecret
from mcp_gateway.secrets import decrypt, encrypt
from tests.e2e.conftest import (
    _TEST_DB_URL,
    bootstrap_and_login,
    create_agent,
    create_workspace,
)


def _fresh_session_factory() -> async_sessionmaker:
    """A session factory bound to the caller's event loop (for sync tests)."""
    return async_sessionmaker(
        create_async_engine(_TEST_DB_URL, poolclass=NullPool), expire_on_commit=False
    )



def test_secret_encrypt_decrypt_roundtrip() -> None:
    key = b"k" * 32
    blob = encrypt("super-secret-value", key)
    assert "super-secret-value" not in blob
    assert decrypt(blob, key) == "super-secret-value"


def test_config_list_masks_secrets(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/admin/config")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revision"] >= 1
    assert body["sections"] == [
        "general",
        "authentication",
        "sso-oidc",
        "tools-discovery",
        "mcp-servers",
        "containers-resources",
        "security-approvals",
        "monitoring-audit",
    ]
    hidden = {entry["key"] for entry in body["entries"] if entry["ui_hidden"]}
    assert {"setup_completed", "docker_socket", "rbac_cache_ttl"} <= hidden
    visible_sections = {
        entry["section"] for entry in body["entries"] if not entry["ui_hidden"]
    }
    assert visible_sections == set(body["sections"])
    secrets = [entry for entry in body["entries"] if entry["secret"]]
    assert secrets
    assert all(entry["value"] is None for entry in secrets)
    approval = next(entry for entry in secrets if entry["key"] == "approval_secret")
    assert approval["configured"] is True  # generated on first boot
    assert approval["hint"] and "secret" not in approval["hint"].lower()


def test_oidc_client_secret_is_settable_from_the_oidc_section(client: TestClient) -> None:
    bootstrap_and_login(client)
    listed = client.get("/api/admin/config").json()
    entry = next(e for e in listed["entries"] if e["key"] == "oidc_client_secret")
    assert entry["secret"] is True
    assert entry["section"] == "sso-oidc"
    assert entry["value"] is None
    assert entry["configured"] is False

    value = "oidc-facade-secret"
    resp = client.put(
        "/api/admin/config/secrets/oidc_client_secret",
        json={"value": value, "expected_revision": listed["revision"]},
    )
    assert resp.status_code == 200, resp.text

    listed = client.get("/api/admin/config").json()
    entry = next(e for e in listed["entries"] if e["key"] == "oidc_client_secret")
    assert entry["section"] == "sso-oidc"
    assert entry["configured"] is True
    assert entry["value"] is None
    assert value not in (entry["hint"] or "")
    assert ConfigStore.instance().get_secret("oidc_client_secret") == value

    cleared = client.delete(
        "/api/admin/config/secrets/oidc_client_secret",
        params={"expected_revision": listed["revision"]},
    )
    assert cleared.status_code == 200, cleared.text
    assert ConfigStore.instance().get_secret("oidc_client_secret") is None


def test_long_secret_hint_fits_column(client: TestClient) -> None:
    """Long secrets must not overflow ``app_secrets.hint`` (varchar(64))."""
    bootstrap_and_login(client)
    value = "long-oidc-secret-" + "x" * 200
    revision = client.get("/api/admin/config").json()["revision"]

    resp = client.put(
        "/api/admin/config/secrets/oidc_client_secret",
        json={"value": value, "expected_revision": revision},
    )
    assert resp.status_code == 200, resp.text

    listed = client.get("/api/admin/config").json()
    entry = next(e for e in listed["entries"] if e["key"] == "oidc_client_secret")
    assert entry["configured"] is True
    assert entry["value"] is None
    assert 0 < len(entry["hint"] or "") <= 64
    assert value not in (entry["hint"] or "")
    assert ConfigStore.instance().get_secret("oidc_client_secret") == value

    cleared = client.delete(
        "/api/admin/config/secrets/oidc_client_secret",
        params={"expected_revision": listed["revision"]},
    )
    assert cleared.status_code == 200, cleared.text
    assert ConfigStore.instance().get_secret("oidc_client_secret") is None


def test_config_update_validates_and_uses_optimistic_concurrency(
    client: TestClient,
) -> None:
    bootstrap_and_login(client)
    initial = client.get("/api/admin/config").json()
    revision = initial["revision"]

    resp = client.put(
        "/api/admin/config",
        json={
            "changes": {"log_level": "warning"},
            "expected_revision": revision,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revision"] == revision + 1
    assert resp.json()["restart_required"] == ["log_level"]
    # restart_required values are stored but not applied until a process restart.
    assert ConfigStore.instance().get("log_level") == "warning"
    assert settings.log_level == "info"

    stale = client.put(
        "/api/admin/config",
        json={
            "changes": {"log_level": "info"},
            "expected_revision": revision,
        },
    )
    assert stale.status_code == 409, stale.text

    current = client.get("/api/admin/config").json()["revision"]
    invalid = client.put(
        "/api/admin/config",
        json={"changes": {"log_level": "verbose"}, "expected_revision": current},
    )
    assert invalid.status_code == 400, invalid.text

    # Restore for other tests sharing the process-level settings object.
    restored = client.put(
        "/api/admin/config",
        json={"changes": {"log_level": "info"}, "expected_revision": current},
    )
    assert restored.status_code == 200, restored.text


def test_secret_rotation_is_write_only(client: TestClient) -> None:
    bootstrap_and_login(client)
    value = "rotation-test-webhook-secret"
    revision = client.get("/api/admin/config").json()["revision"]

    resp = client.put(
        "/api/admin/config/secrets/webhook_secret",
        json={"value": value, "expected_revision": revision},
    )
    assert resp.status_code == 200, resp.text

    listed = client.get("/api/admin/config").json()
    entry = next(e for e in listed["entries"] if e["key"] == "webhook_secret")
    assert entry["value"] is None
    assert entry["configured"] is True
    assert entry["hint"] and value not in entry["hint"]

    assert ConfigStore.instance().get_secret("webhook_secret") == value

    import asyncio

    async def _read_ciphertext() -> str:
        async with _fresh_session_factory()() as db:
            result = await db.execute(
                select(AppSecret).where(AppSecret.key == "webhook_secret")
            )
            return result.scalar_one().ciphertext

    blob = asyncio.run(_read_ciphertext())
    assert value not in blob

    cleared = client.delete(
        "/api/admin/config/secrets/webhook_secret",
        params={"expected_revision": listed["revision"]},
    )
    assert cleared.status_code == 200, cleared.text
    assert ConfigStore.instance().get_secret("webhook_secret") is None


def test_legacy_settings_api_uses_store(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.put("/api/admin/settings/rbac_cache_ttl", json={"value": "42"})
    assert resp.status_code == 200, resp.text
    assert ConfigStore.instance().get("rbac_cache_ttl") == 42

    invalid = client.put("/api/admin/settings/rbac_cache_ttl", json={"value": "abc"})
    assert invalid.status_code == 400, invalid.text


def test_reload_endpoint(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.post("/api/admin/config/reload")
    assert resp.status_code == 200, resp.text
    assert resp.json()["revision"] >= 1


def test_agent_mcp_url_uses_saved_public_base_url(client: TestClient) -> None:
    """The UI must show the saved URL even while OAuth metadata awaits a restart."""
    bootstrap_and_login(client)
    initial = client.get("/api/admin/config").json()
    revision = initial["revision"]

    resp = client.put(
        "/api/admin/config",
        json={
            "changes": {"public_base_url": "https://mcp.example.test/"},
            "expected_revision": revision,
        },
    )
    assert resp.status_code == 200, resp.text
    assert "public_base_url" in resp.json()["restart_required"]
    # Startup-bound consumers keep the old value until the process restarts.
    assert settings.public_base_url == ""

    ws = create_workspace(client, "mcp-url-ws")
    agent = create_agent(client, "mcp-url-agent", [], ws["id"])
    assert agent["mcp_url"] == f"https://mcp.example.test/mcp/{agent['guid']}"


def test_config_state_singleton() -> None:
    import asyncio

    async def _count() -> int:
        async with _fresh_session_factory()() as db:
            return (await db.execute(text("SELECT COUNT(*) FROM config_state"))).scalar_one()

    assert asyncio.run(_count()) == 1


def test_concurrent_config_updates_only_one_wins(client: TestClient) -> None:
    import asyncio

    from mcp_gateway.config_store import ConfigRevisionConflict

    bootstrap_and_login(client)
    factory = _fresh_session_factory()
    store = ConfigStore.instance()
    revision = store.revision

    async def _attempt(level: str) -> int | ConfigRevisionConflict:
        try:
            return await store.update(
                {"log_level": level},
                expected_revision=revision,
                actor="concurrency-test",
                factory=factory,
            )
        except ConfigRevisionConflict as exc:
            return exc

    async def _race() -> list[int | ConfigRevisionConflict]:
        return list(await asyncio.gather(_attempt("error"), _attempt("warning")))

    results = asyncio.run(_race())
    assert sum(isinstance(result, ConfigRevisionConflict) for result in results) == 1
    assert sum(isinstance(result, int) for result in results) == 1
    assert store.revision == revision + 1


async def test_config_preload_releases_loop_bound_connections() -> None:
    """Import-time preload must not poison uvicorn's lifespan event loop."""
    from mcp_gateway.db.session import engine, session_factory
    from mcp_gateway.main import _preload_config

    assert engine is not None
    assert session_factory is not None
    await asyncio.to_thread(_preload_config)

    async with session_factory() as db:
        assert (await db.execute(text("SELECT 1"))).scalar_one() == 1
