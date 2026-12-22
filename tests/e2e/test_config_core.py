"""E2E coverage for the DB-backed configuration core."""

from __future__ import annotations

import pytest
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
    secrets = [entry for entry in body["entries"] if entry["secret"]]
    assert secrets
    assert all(entry["value"] is None for entry in secrets)
    approval = next(entry for entry in secrets if entry["key"] == "approval_secret")
    assert approval["configured"] is True  # generated on first boot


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


def test_draft_secret_changes_save_with_the_config_form(client: TestClient) -> None:
    """Keep/replace/clear ride the same revisioned save as ordinary values."""
    bootstrap_and_login(client)
    listed = client.get("/api/admin/config").json()
    revision = listed["revision"]
    value = "draft-oidc-secret"

    saved = client.put(
        "/api/admin/config",
        json={
            "changes": {"rbac_cache_ttl": 45},
            "secrets": {"oidc_client_secret": value},
            "expected_revision": revision,
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert {"rbac_cache_ttl", "oidc_client_secret"} <= set(body["applied"])
    revision = body["revision"]

    listed = client.get("/api/admin/config").json()
    entry = next(e for e in listed["entries"] if e["key"] == "oidc_client_secret")
    assert entry["configured"] is True
    assert entry["value"] is None
    assert value not in (entry["hint"] or "")
    assert ConfigStore.instance().get_secret("oidc_client_secret") == value
    assert next(e for e in listed["entries"] if e["key"] == "rbac_cache_ttl")["value"] == 45

    # Keep: a save that omits the secret leaves it untouched.
    kept = client.put(
        "/api/admin/config",
        json={"changes": {"rbac_cache_ttl": 30}, "expected_revision": revision},
    )
    assert kept.status_code == 200, kept.text
    revision = kept.json()["revision"]
    assert ConfigStore.instance().get_secret("oidc_client_secret") == value

    # Clear commits together with a value change.
    cleared = client.put(
        "/api/admin/config",
        json={
            "changes": {"rbac_cache_ttl": 60},
            "secrets": {"oidc_client_secret": None},
            "expected_revision": revision,
        },
    )
    assert cleared.status_code == 200, cleared.text
    revision = cleared.json()["revision"]
    assert ConfigStore.instance().get_secret("oidc_client_secret") is None
    listed = client.get("/api/admin/config").json()
    assert (
        next(e for e in listed["entries"] if e["key"] == "oidc_client_secret")["configured"]
        is False
    )

    # A stale revision saves nothing, including the secret.
    stale = client.put(
        "/api/admin/config",
        json={
            "changes": {"rbac_cache_ttl": 1},
            "secrets": {"oidc_client_secret": "stale-secret"},
            "expected_revision": revision - 1,
        },
    )
    assert stale.status_code == 409, stale.text
    assert ConfigStore.instance().get_secret("oidc_client_secret") is None
    listed = client.get("/api/admin/config").json()
    assert next(e for e in listed["entries"] if e["key"] == "rbac_cache_ttl")["value"] == 60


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
            result = await db.execute(select(AppSecret).where(AppSecret.key == "webhook_secret"))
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


def test_agent_mcp_url_uses_saved_public_base_url(client: TestClient) -> None:
    """The UI must show the saved URL even while OAuth metadata awaits a restart."""
    bootstrap_and_login(client)
    initial = client.get("/api/admin/config").json()
    revision = initial["revision"]

    resp = client.put(
        "/api/admin/config",
        json={
            "changes": {
                "public_base_url": "https://mcp.example.test/",
                # An https base URL with an insecure session cookie is rejected.
                "session_cookie_secure": True,
            },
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


def test_config_state_singleton(fresh_db) -> None:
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


def test_lifespan_owns_db_config_load(client: TestClient) -> None:
    """The lifespan (not import/construction) loads the DB config snapshot.

    Replaces the import-time preload regression test: construction no longer
    runs an ``asyncio.run`` preload, so the invariant is that entering the app
    lifespan loads the store on the serving loop before requests are served.
    """
    assert ConfigStore.instance().loaded


def test_serving_entrypoint_preloads_config_before_construction(fresh_db) -> None:
    """The serving wrapper applies DB config BEFORE ``create_app`` snapshots it.

    Construction-bound consumers (here the tool cache TTL) read ``settings``
    while the app is built, so a restart-required key changed in the DB must be
    visible to them on the next start. The import-time preload used to cover
    this; the serving wrapper now preloads in the server's own loop. The
    settings singleton outlives the test, so restore it (and the seeded row).
    """
    import asyncio

    from mcp_gateway.db.models import AppConfig, ConfigState
    from mcp_gateway.main import create_serving_app

    factory = _fresh_session_factory()
    original_ttl = settings.tool_cache_ttl_seconds

    async def _seed() -> None:
        async with factory() as db:
            db.add(
                AppConfig(
                    key="tool_cache_ttl_seconds",
                    value=123,
                    revision=2,
                    updated_by="serving-preload-test",
                )
            )
            state = await db.get(ConfigState, 1)
            assert state is not None
            state.revision = 2
            await db.commit()

    async def _restore() -> None:
        async with factory() as db:
            row = await db.get(AppConfig, "tool_cache_ttl_seconds")
            if row is not None:
                await db.delete(row)
            state = await db.get(ConfigState, 1)
            if state is not None:
                state.revision = 1
            await db.commit()

    asyncio.run(_seed())
    serving = create_serving_app()
    try:
        with pytest.raises(RuntimeError):
            _ = serving.app
        with TestClient(serving) as c:
            assert c.get("/healthz").status_code == 200
            # create_app() ran after the preload, so the construction-bound
            # consumer saw the DB value instead of the import-time default.
            assert serving.app.state.tool_cache.default_ttl_seconds == 123
            assert settings.tool_cache_ttl_seconds == 123
    finally:
        settings.tool_cache_ttl_seconds = original_ttl
        asyncio.run(_restore())


def test_exposed_runtime_tuning_keys_listed_and_hot_applied(client: TestClient) -> None:
    """rbac_cache_ttl and db_retry_* are editable Settings keys, not hidden wiring."""
    bootstrap_and_login(client)
    listed = client.get("/api/admin/config").json()
    assert "database" in listed["sections"]
    assert listed["section_labels"]["database"] == "Database"
    entries = {entry["key"]: entry for entry in listed["entries"]}
    expected = {
        "rbac_cache_ttl": ("tools-discovery", 30),
        "db_retry_max_attempts": ("database", 3),
        "db_retry_base_delay_ms": ("database", 100),
        "db_retry_max_delay_ms": ("database", 5000),
    }
    for key, (section, default) in expected.items():
        entry = entries[key]
        assert entry["ui_hidden"] is False
        assert entry["section"] == section
        assert entry["restart_required"] is False
        assert entry["minimum"] == 1
        assert entry["value"] == default

    revision = listed["revision"]
    store = ConfigStore.instance()
    original_settings = (
        settings.rbac_cache_ttl,
        settings.db_retry_max_attempts,
        settings.db_retry_base_delay_ms,
        settings.db_retry_max_delay_ms,
    )
    changes = {
        "rbac_cache_ttl": 45,
        "db_retry_max_attempts": 5,
        "db_retry_base_delay_ms": 250,
        "db_retry_max_delay_ms": 9000,
    }
    try:
        resp = client.put(
            "/api/admin/config",
            json={"changes": changes, "expected_revision": revision},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["restart_required"] == []
        assert set(body["applied_now"]) == set(changes)
        for key, value in changes.items():
            assert store.get(key) == value
            assert getattr(settings, key) == value

        listed = client.get("/api/admin/config").json()
        entries = {entry["key"]: entry for entry in listed["entries"]}
        for key, value in changes.items():
            assert entries[key]["value"] == value
            assert entries[key]["configured"] is True
            assert entries[key]["pending_restart"] is False

        rejected = client.put(
            "/api/admin/config",
            json={"changes": {"db_retry_max_attempts": 0}, "expected_revision": listed["revision"]},
        )
        assert rejected.status_code == 400, rejected.text
        assert store.get("db_retry_max_attempts") == 5
    finally:
        current = client.get("/api/admin/config").json()["revision"]
        restored = client.put(
            "/api/admin/config",
            json={
                "changes": {
                    "rbac_cache_ttl": original_settings[0],
                    "db_retry_max_attempts": original_settings[1],
                    "db_retry_base_delay_ms": original_settings[2],
                    "db_retry_max_delay_ms": original_settings[3],
                },
                "expected_revision": current,
            },
        )
        assert restored.status_code == 200, restored.text
