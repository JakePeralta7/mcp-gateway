"""Database-backed MCP catalog API tests."""

from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from mcp_gateway.db import session as db_session
from mcp_gateway.db.models import CatalogState, Mcp, McpCatalogEntry
from mcp_gateway.db.revisioned import STATE_ID
from mcp_gateway.mcps.catalog import get_catalog
from mcp_gateway.mcps.catalog_store import CatalogStore, catalog_store
from tests.e2e.conftest import bootstrap_and_login, create_mcp, get_workspace


class _BumpAfterRowsSession:
    """Session proxy committing a concurrent bump after the rows SELECT.

    Deterministically reproduces a writer committing between a reload's row
    read and its revision read: the first SELECT of ``entity`` rows executed
    through this proxy runs ``bump`` (on a separate real session) before the
    caller consumes the already-fetched rows.
    """

    def __init__(self, session, entity, bump) -> None:
        self._session = session
        self._entity = entity
        self._bump = bump

    async def __aenter__(self):
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._session.__aexit__(*exc)

    async def execute(self, statement, *args, **kwargs):
        result = await self._session.execute(statement, *args, **kwargs)
        descriptions = getattr(statement, "column_descriptions", None) or []
        if (
            self._bump is not None
            and descriptions
            and descriptions[0].get("entity") is self._entity
        ):
            bump, self._bump = self._bump, None
            await bump()
        return result

    def __getattr__(self, name: str):
        return getattr(self._session, name)


def _entry(key: str = "test-catalog") -> dict:
    return {
        "key": key,
        "name": "Test Catalog",
        "description": "Created by the catalog API test",
        "image": "example/test:latest",
        "command": ["serve"],
        "env": [{"name": "TEST_TOKEN", "description": "API token", "secret": True}],
        "persistent": False,
        "data_path": None,
        "tool_annotations": {"default": {"readOnlyHint": True}},
        "transport": "stdio",
        "container_port": None,
        "path": "/mcp",
        "publish": True,
        "network": None,
        "headers": {},
    }


def test_catalog_is_seeded_and_listed(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = client.get("/api/admin/mcp-catalog").json()
    assert data["revision"] >= 1
    assert any(entry["key"] == "everything" for entry in data["entries"])
    seeded = next(entry for entry in data["entries"] if entry["key"] == "everything")
    assert seeded["source"] == "builtin"
    assert seeded["drifted"] is False
    assert "tool_annotations" in seeded


def test_editing_builtin_marks_drift(client: TestClient) -> None:
    bootstrap_and_login(client)
    listed = client.get("/api/admin/mcp-catalog").json()
    seeded = next(entry for entry in listed["entries"] if entry["key"] == "everything")

    resp = client.put(
        "/api/admin/mcp-catalog/everything",
        json={**seeded, "name": "Locally customized"},
        params={"expected_revision": listed["revision"]},
    )
    assert resp.status_code == 200, resp.text

    updated = next(
        entry
        for entry in client.get("/api/admin/mcp-catalog").json()["entries"]
        if entry["key"] == "everything"
    )
    assert updated["source"] == "builtin"
    assert updated["drifted"] is True


def test_catalog_crud_uses_revision(client: TestClient) -> None:
    bootstrap_and_login(client)
    initial = client.get("/api/admin/mcp-catalog").json()["revision"]

    created = client.post(
        "/api/admin/mcp-catalog",
        json=_entry(),
        params={"expected_revision": initial},
    )
    assert created.status_code == 201, created.text
    assert created.json()["revision"] == initial + 1

    listed = client.get("/api/admin/mcp-catalog").json()
    assert listed["revision"] == initial + 1
    entry = next(e for e in listed["entries"] if e["key"] == "test-catalog")
    assert entry["source"] == "custom"
    assert entry["env"][0]["secret"] is True

    stale = client.put(
        "/api/admin/mcp-catalog/test-catalog",
        json={**_entry(), "name": "Stale"},
        params={"expected_revision": initial},
    )
    assert stale.status_code == 409, stale.text

    # Round-trip the full GET payload, including read-only metadata, as the UI does.
    updated = client.put(
        "/api/admin/mcp-catalog/test-catalog",
        json={**entry, "name": "Renamed Catalog"},
        params={"expected_revision": listed["revision"]},
    )
    assert updated.status_code == 200, updated.text
    assert client.get("/api/admin/mcps/catalog/test-catalog").json()["name"] == "Renamed Catalog"

    deleted = client.delete(
        "/api/admin/mcp-catalog/test-catalog",
        params={"expected_revision": updated.json()["revision"]},
    )
    assert deleted.status_code == 204, deleted.text
    remaining = client.get("/api/admin/mcp-catalog").json()["entries"]
    assert all(entry["key"] != "test-catalog" for entry in remaining)


async def test_builtin_catalog_reads_db_rows_not_snapshot(client: TestClient) -> None:
    bootstrap_and_login(client)
    revision = client.get("/api/admin/mcp-catalog").json()["revision"]
    created = client.post(
        "/api/admin/mcp-catalog",
        json=_entry("builtin-db-read"),
        params={"expected_revision": revision},
    )
    assert created.status_code == 201, created.text

    # Mutate the DB row directly, bypassing the store reload, as another
    # replica's committed write would appear before this process reloads its
    # in-process snapshot. The builtin admin GETs must follow the DB row.
    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:
        row = (
            await db.execute(
                select(McpCatalogEntry).where(McpCatalogEntry.key == "builtin-db-read")
            )
        ).scalar_one()
        row.name = "Db Row Name"
        await db.commit()
    assert get_catalog("builtin-db-read") is not None
    assert get_catalog("builtin-db-read").name == "Test Catalog"  # snapshot not reloaded

    builtin = client.get("/api/admin/mcps/catalog/builtin-db-read")
    assert builtin.status_code == 200, builtin.text
    assert builtin.json()["name"] == "Db Row Name"
    builtin_listed = client.get("/api/admin/mcps/catalog").json()
    assert next(e for e in builtin_listed if e["key"] == "builtin-db-read")["name"] == "Db Row Name"
    admin_listed = client.get("/api/admin/mcp-catalog").json()["entries"]
    assert next(e for e in admin_listed if e["key"] == "builtin-db-read")["name"] == "Db Row Name"

    # A tombstoned row disappears from both builtin reads (404 on single GET).
    async with db_session.session_factory() as db:
        row = (
            await db.execute(
                select(McpCatalogEntry).where(McpCatalogEntry.key == "builtin-db-read")
            )
        ).scalar_one()
        row.deleted = True
        await db.commit()
    assert client.get("/api/admin/mcps/catalog/builtin-db-read").status_code == 404
    remaining = client.get("/api/admin/mcps/catalog").json()
    assert all(entry["key"] != "builtin-db-read" for entry in remaining)


async def test_builtin_catalog_read_applies_shipped_high_privilege_floor(
    client: TestClient,
) -> None:
    bootstrap_and_login(client)
    # Simulate a row seeded before migration 0004: the column keeps its
    # migration default even though the shipped YAML marks the MCP high
    # privilege. The policy write guard already enforces DB OR shipped; the
    # catalog read the UI consumes must report the same effective value.
    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:
        row = (
            await db.execute(select(McpCatalogEntry).where(McpCatalogEntry.key == "github"))
        ).scalar_one()
        row.high_privilege = False
        await db.commit()

    listed = client.get("/api/admin/mcps/catalog").json()
    assert next(e for e in listed if e["key"] == "github")["high_privilege"] is True
    assert client.get("/api/admin/mcps/catalog/github").json()["high_privilege"] is True
    # Non-high shipped entries keep their stored (false) value.
    assert next(e for e in listed if e["key"] == "everything")["high_privilege"] is False


def test_catalog_delete_blocked_while_mcp_uses_it(client: TestClient) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    create_mcp(client, "uses-catalog", workspace["id"], catalog_key="everything", enabled=False)

    listed = client.get("/api/admin/mcp-catalog").json()
    resp = client.delete(
        "/api/admin/mcp-catalog/everything",
        params={"expected_revision": listed["revision"]},
    )
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "catalog_in_use"
    assert body["blockers"] == ["uses-catalog"]
    assert isinstance(body["detail"], str) and body["detail"]


def test_catalog_validates_secret_defaults_and_duplicate_env(client: TestClient) -> None:
    bootstrap_and_login(client)
    revision = client.get("/api/admin/mcp-catalog").json()["revision"]
    bad_secret = _entry("bad-secret")
    bad_secret["env"][0]["default"] = "do-not-commit"
    resp = client.post(
        "/api/admin/mcp-catalog", json=bad_secret, params={"expected_revision": revision}
    )
    assert resp.status_code in (400, 422), resp.text

    duplicate = _entry("duplicate-env")
    duplicate["env"] = [
        {"name": "SAME"},
        {"name": "SAME"},
    ]
    resp = client.post(
        "/api/admin/mcp-catalog", json=duplicate, params={"expected_revision": revision}
    )
    assert resp.status_code == 400, resp.text
    # Domain-error text is logged server-side, not echoed (leak removal).
    assert resp.json()["detail"] == "invalid catalog entry"

    bad_http = _entry("bad-http")
    bad_http["transport"] = "http"
    resp = client.post(
        "/api/admin/mcp-catalog", json=bad_http, params={"expected_revision": revision}
    )
    assert resp.status_code in (400, 422), resp.text

    unknown_field = _entry("unknown-field")
    unknown_field["unexpected"] = True
    resp = client.post(
        "/api/admin/mcp-catalog", json=unknown_field, params={"expected_revision": revision}
    )
    assert resp.status_code in (400, 422), resp.text


def test_catalog_rejects_disallowed_network(client: TestClient) -> None:
    bootstrap_and_login(client)
    revision = client.get("/api/admin/mcp-catalog").json()["revision"]
    for network in ("host", "default", "arbitrary-net"):
        bad = _entry(f"bad-net-{network}")
        bad["network"] = network
        resp = client.post(
            "/api/admin/mcp-catalog", json=bad, params={"expected_revision": revision}
        )
        assert resp.status_code in (400, 422), (network, resp.text)

    # The configured gateway network remains allowed through DB CRUD.
    from mcp_gateway.config import settings

    ok = _entry("gateway-net-ok")
    ok["network"] = settings.mcp_gateway_network
    created = client.post("/api/admin/mcp-catalog", json=ok, params={"expected_revision": revision})
    assert created.status_code == 201, created.text
    deleted = client.delete(
        "/api/admin/mcp-catalog/gateway-net-ok",
        params={"expected_revision": created.json()["revision"]},
    )
    assert deleted.status_code == 204, deleted.text


async def test_deleted_seeded_entry_stays_deleted_across_reseed(client: TestClient) -> None:
    bootstrap_and_login(client)
    listed = client.get("/api/admin/mcp-catalog").json()
    resp = client.delete(
        "/api/admin/mcp-catalog/everything",
        params={"expected_revision": listed["revision"]},
    )
    assert resp.status_code == 204, resp.text

    # Simulate a process restart: startup re-runs the seed step.
    assert db_session.session_factory is not None
    await catalog_store.start(db_session.session_factory)

    remaining = client.get("/api/admin/mcp-catalog").json()["entries"]
    assert all(entry["key"] != "everything" for entry in remaining)


async def test_mcp_snapshot_omits_secret_env_values(client: TestClient) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    listed = client.get("/api/admin/mcp-catalog").json()
    created = client.post(
        "/api/admin/mcp-catalog",
        json=_entry("secret-catalog"),
        params={"expected_revision": listed["revision"]},
    )
    assert created.status_code == 201, created.text

    resp = client.post(
        "/api/admin/mcps",
        json={
            "name": "secret-mcp",
            "catalog_key": "secret-catalog",
            "workspace_id": workspace["id"],
            "enabled": False,
            "env": {"TEST_TOKEN": "do-not-persist-in-snapshot"},
        },
    )
    assert resp.status_code == 201, resp.text
    mcp_id = resp.json()["id"]
    data = client.get(f"/api/admin/mcps/{mcp_id}").json()
    assert data["redacted_env"] == ["TEST_TOKEN"]
    assert "do-not-persist-in-snapshot" not in json.dumps(data["container"]["env"])

    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:
        row = (await db.execute(select(Mcp).where(Mcp.id == mcp_id))).scalar_one()
    assert "do-not-persist-in-snapshot" not in json.dumps(row.container_json)


async def test_concurrent_catalog_writes_only_one_wins(client: TestClient) -> None:
    bootstrap_and_login(client)
    assert db_session.session_factory is not None
    revision = catalog_store.revision

    async def _attempt(key: str) -> object:
        try:
            return await catalog_store.create(
                _entry(key), actor="concurrency-test", expected_revision=revision
            )
        except Exception as exc:  # noqa: BLE001 - inspect the concrete conflict below
            return exc

    from mcp_gateway.mcps.catalog_store import CatalogRevisionConflict

    results = await asyncio.gather(_attempt("concurrent-a"), _attempt("concurrent-b"))
    assert sum(isinstance(result, CatalogRevisionConflict) for result in results) == 1
    assert catalog_store.revision == revision + 1


async def test_catalog_reload_retries_when_bumped_mid_read(client: TestClient) -> None:
    """A commit between the row read and the revision read must not tag stale rows.

    The hooked session commits a rename + revision bump from a second session
    after the reload's rows SELECT has executed but before it reads the
    revision. The reload must notice the revision moved, retry, and finish
    with the NEW rows at the NEW revision - never the old rows labelled with
    the new revision (which both NOTIFY and polls would then ignore forever).
    """
    bootstrap_and_login(client)
    assert db_session.session_factory is not None
    real_factory = db_session.session_factory
    observer = CatalogStore()
    await observer.start(real_factory)
    baseline = observer.revision
    key = "everything"
    bumped_name = "Bumped During Reload"
    seeded = get_catalog(key)
    assert seeded is not None and seeded.name != bumped_name
    bumped = False

    async def bump_once() -> None:
        nonlocal bumped
        if bumped:
            return
        bumped = True
        async with real_factory() as db:
            async with db.begin():
                row = (
                    await db.execute(select(McpCatalogEntry).where(McpCatalogEntry.key == key))
                ).scalar_one()
                row.name = bumped_name
                row.revision = baseline + 1
                row.updated_by = "race-test"
                state = await db.get(CatalogState, STATE_ID)
                assert state is not None
                state.revision = baseline + 1

    def hooked_factory():
        return _BumpAfterRowsSession(real_factory(), McpCatalogEntry, bump_once)

    await observer.reload(hooked_factory)
    assert bumped
    assert observer.revision == baseline + 1
    entry = get_catalog(key)
    assert entry is not None
    assert entry.name == bumped_name
