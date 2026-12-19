"""Staged catalog revisions (T25a): stage -> preflight -> promote -> rollback.

Runs against the real test Postgres harness (``client`` fixture). No live
deployment database or running stack is involved. Startup sync is invoked
through ``catalog_store.sync_on_startup`` with ``load_catalog`` monkeypatched
to simulate a shipped-catalog change between image builds.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from mcp_gateway.db import session as db_session
from mcp_gateway.db.models import (
    CatalogRevision,
    CatalogState,
    McpCatalogEntry,
    Policy,
    PolicyPermission,
)
from mcp_gateway.db.revisioned import STATE_ID
from mcp_gateway.mcps import catalog_store as catalog_store_module
from mcp_gateway.mcps.catalog import entry_hash, load_catalog
from mcp_gateway.mcps.catalog_store import (
    CatalogPromoteConflict,
    catalog_store,
)
from tests.e2e.conftest import bootstrap_and_login, create_mcp, get_workspace

_NEW_IMAGE = "example/test:v2@" + "sha256:" + "b" * 64


def _shipped_with_everything_change() -> dict:
    shipped = load_catalog()
    changed = replace(
        shipped["everything"],
        image=_NEW_IMAGE,
    )
    changed = replace(changed, seed_hash=entry_hash(changed))
    return {**shipped, "everything": changed}


def _list_revisions(client: TestClient) -> dict:
    resp = client.get("/api/admin/mcp-catalog/revisions")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _catalog_revision(client: TestClient) -> int:
    return client.get("/api/admin/mcp-catalog").json()["revision"]


def _live_image(key: str = "everything") -> str:
    async def _read() -> str:
        assert db_session.session_factory is not None
        async with db_session.session_factory() as db:
            row = (
                await db.execute(select(McpCatalogEntry).where(McpCatalogEntry.key == key))
            ).scalar_one()
            return row.image

    from tests.e2e.conftest import _run_coroutine

    return _run_coroutine(_read)  # type: ignore[return-value]


async def test_fresh_install_auto_promotes_initial_revision(client: TestClient) -> None:
    bootstrap_and_login(client)
    data = _list_revisions(client)
    assert len(data["revisions"]) == 1
    first = data["revisions"][0]
    assert first["state"] == "promoted"
    assert first["source"] == "startup-sync"
    assert data["promoted_revision_id"] == first["id"]
    assert data["previous_promoted_revision_id"] is None
    # Seed-once behavior preserved end-to-end: entries are live.
    listed = client.get("/api/admin/mcp-catalog").json()
    assert any(entry["key"] == "everything" for entry in listed["entries"])


async def test_unchanged_catalog_creates_no_new_revision(client: TestClient) -> None:
    bootstrap_and_login(client)
    before = _list_revisions(client)["revisions"]
    outcome = await catalog_store.sync_on_startup()
    assert outcome == "unchanged"
    after = _list_revisions(client)["revisions"]
    assert [r["id"] for r in after] == [r["id"] for r in before]


async def test_existing_deployment_stages_without_touching_live_rows(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    original_image = _live_image()
    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_everything_change)
    outcome = await catalog_store.sync_on_startup()
    assert outcome == "staged"
    # Live rows keep serving the promoted revision until an explicit promote.
    assert _live_image() == original_image

    data = _list_revisions(client)
    staged = data["revisions"][-1]
    assert staged["state"] == "staged"
    assert data["promoted_revision_id"] == data["revisions"][0]["id"]

    detail = client.get(f"/api/admin/mcp-catalog/revisions/{staged['id']}").json()
    assert detail["preflight"]["ok"] is True
    assert detail["preflight"]["errors"] == []
    changed = detail["preflight"]["diff"]["changed"]
    assert [c["key"] for c in changed] == ["everything"]
    assert changed[0]["fields"]["image"]["to"] == _NEW_IMAGE
    snapshot_entry = next(e for e in detail["snapshot"] if e["key"] == "everything")
    assert snapshot_entry["image"] == _NEW_IMAGE


async def test_first_boot_after_upgrade_stages_existing_catalog(
    client: TestClient,
) -> None:
    """Pre-T25a deployment shape: live rows exist, no revisions, no pointer."""
    bootstrap_and_login(client)
    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:
        async with db.begin():
            state = await db.get(CatalogState, STATE_ID)
            assert state is not None
            state.promoted_revision_id = None
            state.previous_promoted_revision_id = None
            for revision in (await db.execute(select(CatalogRevision))).scalars().all():
                await db.delete(revision)
    original_image = _live_image()
    outcome = await catalog_store.sync_on_startup()
    assert outcome == "staged"
    assert _live_image() == original_image
    data = _list_revisions(client)
    assert data["promoted_revision_id"] is None
    assert data["revisions"][-1]["state"] == "staged"


async def test_preflight_rejection_leaves_live_rows_untouched(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    original_image = _live_image()

    def _invalid_shipped() -> dict:
        shipped = load_catalog()
        bad = replace(shipped["everything"], image="--privileged")
        return {**shipped, "everything": bad}

    monkeypatch.setattr(catalog_store_module, "load_catalog", _invalid_shipped)
    outcome = await catalog_store.sync_on_startup()
    assert outcome == "rejected"
    assert _live_image() == original_image

    data = _list_revisions(client)
    rejected = data["revisions"][-1]
    assert rejected["state"] == "rejected"
    detail = client.get(f"/api/admin/mcp-catalog/revisions/{rejected['id']}").json()
    assert detail["preflight"]["ok"] is False
    assert any("everything" in error for error in detail["preflight"]["errors"])

    # Promote re-runs preflight and surfaces the failure without applying.
    resp = client.post(
        f"/api/admin/mcp-catalog/revisions/{rejected['id']}/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "catalog_preflight_failed"
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["errors"]
    assert _live_image() == original_image
    assert _list_revisions(client)["promoted_revision_id"] == data["revisions"][0]["id"]


async def test_promote_applies_moves_pointer_ticks_and_rollback_restores(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    original_image = _live_image()
    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_everything_change)
    assert await catalog_store.sync_on_startup() == "staged"
    staged_id = _list_revisions(client)["revisions"][-1]["id"]

    ticks = {"count": 0}

    class _FakeManager:
        async def tick(self) -> None:
            ticks["count"] += 1

    from mcp_gateway.api import catalog as catalog_api

    monkeypatch.setattr(catalog_api, "get_manager", lambda request: _FakeManager())

    resp = client.post(
        f"/api/admin/mcp-catalog/revisions/{staged_id}/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 200, resp.text
    promoted = resp.json()
    assert promoted["promoted_revision_id"] == staged_id
    assert promoted["previous_promoted_revision_id"] is not None
    assert ticks["count"] == 1
    assert _live_image() == _NEW_IMAGE

    data = _list_revisions(client)
    states = {r["id"]: r["state"] for r in data["revisions"]}
    assert states[staged_id] == "promoted"
    assert states[promoted["previous_promoted_revision_id"]] == "superseded"

    # Stale expectation: a second promote from the same read conflicts.
    stale = client.post(
        f"/api/admin/mcp-catalog/revisions/{staged_id}/promote",
        params={"expected_revision": promoted["revision"] - 1},
    )
    assert stale.status_code == 409, stale.text

    # Rollback re-applies the previous snapshot (rows match rev1 payload).
    rolled = client.post(
        "/api/admin/mcp-catalog/revisions/rollback",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["promoted_revision_id"] == promoted["previous_promoted_revision_id"]
    assert _live_image() == original_image
    assert ticks["count"] == 2

    # Pointer-pair swap: a second rollback toggles forward again.
    toggled = client.post(
        "/api/admin/mcp-catalog/revisions/rollback",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert toggled.status_code == 200, toggled.text
    assert toggled.json()["promoted_revision_id"] == staged_id
    assert _live_image() == _NEW_IMAGE


async def test_promoted_pointer_concurrency_guard(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_everything_change)
    assert await catalog_store.sync_on_startup() == "staged"
    staged_id = _list_revisions(client)["revisions"][-1]["id"]
    promoted_id = _list_revisions(client)["promoted_revision_id"]

    with pytest.raises(CatalogPromoteConflict):
        await catalog_store.promote(
            staged_id,
            actor="concurrency-test",
            expected_promoted_revision_id=999999,
        )
    # Nothing applied: pointer and live rows unchanged.
    assert _list_revisions(client)["promoted_revision_id"] == promoted_id
    assert _live_image() != _NEW_IMAGE


async def test_hitl_impact_lists_changed_mcp_and_excludes_unchanged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    changed_mcp = create_mcp(
        client, "hitl-changed", workspace["id"], catalog_key="everything", enabled=False
    )
    unchanged_mcp = create_mcp(
        client, "hitl-unchanged", workspace["id"], catalog_key="fetch", enabled=False
    )
    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:
        async with db.begin():
            policy = Policy(workspace_id=workspace["id"], name="hitl-policy", allowed_ips=[])
            db.add(policy)
            await db.flush()
            db.add_all(
                [
                    # whole-tool hitl grant on the MCP whose catalog entry changes
                    PolicyPermission(
                        policy_id=policy.id,
                        mcp_id=changed_mcp["id"],
                        tool_name="dangerous_tool",
                        requires_hitl=True,
                    ),
                    # class grant (T17) on the same changed MCP
                    PolicyPermission(
                        policy_id=policy.id,
                        mcp_id=changed_mcp["id"],
                        tool_name=None,
                        tool_class="destructive",
                        requires_hitl=True,
                    ),
                    # hitl grant on the MCP whose catalog entry does not change
                    PolicyPermission(
                        policy_id=policy.id,
                        mcp_id=unchanged_mcp["id"],
                        tool_name="some_tool",
                        requires_hitl=True,
                    ),
                ]
            )

    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_everything_change)
    assert await catalog_store.sync_on_startup() == "staged"
    staged_id = _list_revisions(client)["revisions"][-1]["id"]
    detail = client.get(f"/api/admin/mcp-catalog/revisions/{staged_id}").json()
    impact = detail["preflight"]["hitl_impact"]
    assert [entry["mcp_id"] for entry in impact] == [changed_mcp["id"]]
    assert impact[0]["catalog_key"] == "everything"
    assert impact[0]["change"] == "changed"
    grant_classes = {g["tool_class"] for g in impact[0]["grants"]}
    grant_tools = {g["tool_name"] for g in impact[0]["grants"]}
    assert "destructive" in grant_classes
    assert "dangerous_tool" in grant_tools


def test_revision_endpoints_require_admin_auth(client: TestClient) -> None:
    # No bootstrap/login: admin cookie dependency must reject.
    assert client.get("/api/admin/mcp-catalog/revisions").status_code in (401, 403)
    assert client.get("/api/admin/mcp-catalog/revisions/1").status_code in (401, 403)


def test_get_missing_revision_is_404(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/admin/mcp-catalog/revisions/999999")
    assert resp.status_code == 404, resp.text
    resp = client.post(
        "/api/admin/mcp-catalog/revisions/999999/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 404, resp.text
