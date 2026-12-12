"""Database-backed MCP catalog API tests."""

from __future__ import annotations

import asyncio
import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from mcp_gateway.db import session as db_session
from mcp_gateway.db.models import Mcp
from mcp_gateway.mcps.catalog_store import catalog_store
from tests.e2e.conftest import bootstrap_and_login, create_mcp, get_workspace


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
    detail = resp.json()["detail"]
    assert detail["code"] == "catalog_in_use"
    assert detail["blockers"] == ["uses-catalog"]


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
    assert "unique" in resp.json()["detail"]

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
    created = client.post(
        "/api/admin/mcp-catalog", json=ok, params={"expected_revision": revision}
    )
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
