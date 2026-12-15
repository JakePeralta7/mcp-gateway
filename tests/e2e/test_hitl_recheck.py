"""HITL post-promotion re-check (T25b): capture, finalize, freshness.

Runs against the real test Postgres harness (``client`` fixture) with a
fake manager seam (``capture_tool_map`` / ``handle`` / ``tick`` over
in-memory handles) -- no containers are launched. Complements the pure
finding tests in ``tests/static/test_hitl_recheck.py`` and the T25a
lifecycle suite.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mcp_gateway.db import session as db_session
from mcp_gateway.db.models import Policy, PolicyPermission
from mcp_gateway.mcps import catalog_store as catalog_store_module
from mcp_gateway.mcps.catalog import entry_hash, load_catalog
from mcp_gateway.mcps.catalog_store import catalog_store
from mcp_gateway.mcps.tool_annotations import classify_tool_class
from tests.e2e.conftest import bootstrap_and_login, create_mcp, get_workspace

_V2 = "example/test:v2@" + "sha256:" + "b" * 64
_V3 = "example/test:v3@" + "sha256:" + "c" * 64


def _shipped_with_image(image: str):
    def _factory() -> dict:
        shipped = load_catalog()
        changed = replace(shipped["everything"], image=image)
        changed = replace(changed, seed_hash=entry_hash(changed))
        return {**shipped, "everything": changed}

    return _factory


def _list_revisions(client: TestClient) -> dict:
    resp = client.get("/api/admin/mcp-catalog/revisions")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _catalog_revision(client: TestClient) -> int:
    return client.get("/api/admin/mcp-catalog").json()["revision"]


def _detail(client: TestClient, revision_id: int) -> dict:
    resp = client.get(f"/api/admin/mcp-catalog/revisions/{revision_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _add_grants(workspace_id: int, mcp_id: int, grants: list[PolicyPermission]) -> None:
    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:
        async with db.begin():
            policy = Policy(workspace_id=workspace_id, name="recheck-policy", allowed_ips=[])
            db.add(policy)
            await db.flush()
            for grant in grants:
                grant.policy_id = policy.id
                grant.mcp_id = mcp_id
                db.add(grant)


class _FakeTool:
    def __init__(self, name: str, *, destructive: bool = False, read_only: bool = False) -> None:
        self.name = name
        self.annotations = SimpleNamespace(
            destructive_hint=True if destructive else None,
            read_only_hint=True if read_only else None,
        )


class _FakeHandle:
    def __init__(self, tools: list[_FakeTool]) -> None:
        self.tools = tools
        self.status = "connected"
        self.session: object | None = object()
        self.error: str | None = None
        self.diagnostic_message: str | None = None

    @property
    def connected(self) -> bool:
        return self.status == "connected" and self.session is not None


class _FakeManager:
    """Manager seam: capture_tool_map / handle / tick over fake handles."""

    def __init__(
        self,
        handles: dict[int, _FakeHandle],
        *,
        on_tick: Any = None,
    ) -> None:
        self.handles = handles
        self.ticks = 0
        self._on_tick = on_tick

    def handle(self, mcp_id: int) -> _FakeHandle | None:
        return self.handles.get(mcp_id)

    def capture_tool_map(self, mcp_id: int) -> tuple[dict[str, str] | None, str | None]:
        handle = self.handles.get(mcp_id)
        if handle is None:
            return None, "no running handle on this replica"
        if not handle.connected:
            return None, f"handle not connected (status={handle.status})"
        return {tool.name: classify_tool_class(tool) for tool in handle.tools}, None

    async def tick(self) -> None:
        self.ticks += 1
        if self._on_tick is not None:
            self._on_tick()


async def _stage_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_image(_V2))
    assert await catalog_store.sync_on_startup() == "staged"


async def test_promote_captures_pre_image_and_finalizes_after_tick(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    mcp = create_mcp(
        client, "recheck-mcp", workspace["id"], catalog_key="everything", enabled=False
    )
    await _add_grants(
        workspace["id"],
        mcp["id"],
        [
            PolicyPermission(tool_name="dangerous_tool", requires_hitl=True),
            PolicyPermission(tool_name=None, tool_class="destructive", requires_hitl=True),
        ],
    )
    handle = _FakeHandle(
        [_FakeTool("dangerous_tool", destructive=True), _FakeTool("read_x", read_only=True)]
    )

    def _relaunch() -> None:
        # The post-promotion relaunch serves a different tool list.
        handle.tools = [
            _FakeTool("read_x", read_only=True),
            _FakeTool("wipe_all", destructive=True),
        ]

    fake = _FakeManager({mcp["id"]: handle}, on_tick=_relaunch)
    from mcp_gateway.api import catalog as catalog_api

    monkeypatch.setattr(catalog_api, "get_manager", lambda request: fake)
    await _stage_v2(monkeypatch)
    staged_id = _list_revisions(client)["revisions"][-1]["id"]

    resp = client.post(
        f"/api/admin/mcp-catalog/revisions/{staged_id}/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["hitl_recheck_status"] == "complete"
    assert fake.ticks == 1

    report = _detail(client, staged_id)["hitl_recheck_report"]
    assert report["status"] == "complete"
    entry = report["mcps"][0]
    # Capture-before-apply ordering: pre-image is the tool list from
    # before the tick relaunched the MCP, not the post-promotion list.
    assert entry["pre_tools"] == {"dangerous_tool": "destructive", "read_x": "read"}
    assert entry["post_tools"] == {"read_x": "read", "wipe_all": "destructive"}
    assert entry["dead_hitl_grants"][0]["tool_name"] == "dangerous_tool"
    new_matches = {(m["tool_name"], m["grant_kind"]) for m in entry["new_tools_under_grants"]}
    assert ("wipe_all", "class") in new_matches
    assert entry["flagged"] is True


async def test_store_promote_pending_then_complete_recheck_lifecycle(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    mcp = create_mcp(
        client, "pending-mcp", workspace["id"], catalog_key="everything", enabled=False
    )
    await _add_grants(
        workspace["id"],
        mcp["id"],
        [PolicyPermission(tool_name="keep_tool", requires_hitl=True)],
    )
    await _stage_v2(monkeypatch)
    staged_id = _list_revisions(client)["revisions"][-1]["id"]

    captured: list[int] = []

    def _provider(mcp_id: int) -> tuple[dict[str, str] | None, str | None]:
        captured.append(mcp_id)
        return {"keep_tool": "write", "gone_tool": "read"}, None

    outcome = await catalog_store.promote(
        staged_id, actor="recheck-test", tool_map_provider=_provider
    )
    assert captured == [mcp["id"]]
    assert outcome.hitl_recheck_status == "pending"
    assert outcome.hitl_recheck_report["mcps"][0]["pre_tools"] == {
        "keep_tool": "write",
        "gone_tool": "read",
    }

    info = await catalog_store.complete_recheck(
        staged_id,
        {mcp["id"]: ({"gone_tool": "read", "new_tool": "write"}, None)},
    )
    assert info.hitl_recheck_status == "complete"
    assert info.hitl_recheck_at is not None
    entry = info.hitl_recheck_report["mcps"][0]
    assert entry["dead_hitl_grants"] == [
        {"policy_id": entry["grants"][0]["policy_id"], "tool_name": "keep_tool"}
    ]
    assert entry["flagged"] is True

    # Idempotent: a second completion returns the settled report unchanged.
    again = await catalog_store.complete_recheck(
        staged_id, {mcp["id"]: ({"keep_tool": "write"}, None)}
    )
    assert again.hitl_recheck_report["mcps"][0]["post_tools"] == {
        "gone_tool": "read",
        "new_tool": "write",
    }


async def test_unavailable_instance_recorded_at_promote_and_complete(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    mcp = create_mcp(
        client, "unreachable-mcp", workspace["id"], catalog_key="everything", enabled=False
    )
    await _stage_v2(monkeypatch)
    staged_id = _list_revisions(client)["revisions"][-1]["id"]

    def _no_handle(mcp_id: int) -> tuple[dict[str, str] | None, str | None]:
        return None, "no running handle on this replica (owned elsewhere)"

    outcome = await catalog_store.promote(
        staged_id, actor="recheck-test", tool_map_provider=_no_handle
    )
    assert outcome.hitl_recheck_status == "pending"
    pending_entry = outcome.hitl_recheck_report["mcps"][0]
    assert pending_entry["pre_tools"] is None
    assert "no running handle" in pending_entry["pre_reason"]

    info = await catalog_store.complete_recheck(
        staged_id, {mcp["id"]: ({"some_tool": "read"}, None)}
    )
    assert info.hitl_recheck_status == "unavailable"
    entry = info.hitl_recheck_report["mcps"][0]
    assert entry["status"] == "unavailable"
    assert "pre-promotion capture unavailable" in entry["reason"]
    assert "no running handle" in entry["reason"]
    assert entry["post_tools"] == {"some_tool": "read"}


async def test_api_promote_with_unreachable_mcp_records_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    workspace = get_workspace(client)
    create_mcp(client, "api-unreachable", workspace["id"], catalog_key="everything", enabled=False)
    fake = _FakeManager({})  # no handle on this replica at all
    from mcp_gateway.api import catalog as catalog_api

    monkeypatch.setattr(catalog_api, "get_manager", lambda request: fake)
    await _stage_v2(monkeypatch)
    staged_id = _list_revisions(client)["revisions"][-1]["id"]

    resp = client.post(
        f"/api/admin/mcp-catalog/revisions/{staged_id}/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["hitl_recheck_status"] == "unavailable"
    entry = _detail(client, staged_id)["hitl_recheck_report"]["mcps"][0]
    assert entry["status"] == "unavailable"
    assert "no running handle" in entry["reason"]


async def test_revision_get_recomputes_diff_against_current_promoted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_and_login(client)
    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_image(_V2))
    assert await catalog_store.sync_on_startup() == "staged"
    rev2_id = _list_revisions(client)["revisions"][-1]["id"]
    monkeypatch.setattr(catalog_store_module, "load_catalog", _shipped_with_image(_V3))
    assert await catalog_store.sync_on_startup() == "staged"
    rev3_id = _list_revisions(client)["revisions"][-1]["id"]
    assert rev3_id != rev2_id

    # Before any promote: fresh and stored diffs agree (baseline = rev1).
    before = _detail(client, rev3_id)
    assert before["current_promoted_revision_id"] != rev3_id
    fresh_before = {c["key"]: c for c in before["diff"]["changed"]}
    assert fresh_before["everything"]["fields"]["image"]["to"] == _V3

    # Promote rev2; no MCPs exist, so the fake only needs tick().
    fake = _FakeManager({})
    from mcp_gateway.api import catalog as catalog_api

    monkeypatch.setattr(catalog_api, "get_manager", lambda request: fake)
    resp = client.post(
        f"/api/admin/mcp-catalog/revisions/{rev2_id}/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 200, resp.text

    after = _detail(client, rev3_id)
    assert after["current_promoted_revision_id"] == rev2_id
    fresh = {c["key"]: c for c in after["diff"]["changed"]}
    # Fresh diff is against the CURRENT promoted pointer (rev2 / _V2)...
    assert fresh["everything"]["fields"]["image"] == {"from": _V2, "to": _V3}
    # ...while the stored stage-time preflight diff still names the
    # rev1 baseline it was computed against.
    stored = {c["key"]: c for c in after["preflight"]["diff"]["changed"]}
    assert stored["everything"]["fields"]["image"]["to"] == _V3
    assert stored["everything"]["fields"]["image"]["from"] != _V2


async def test_stale_connected_handle_owned_elsewhere_is_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lease-loss split-brain guard (fix round 1): a connected handle this
    replica no longer owns must read unavailable pre- and post-promote,
    never as a settled current tool list."""
    from mcp_gateway.mcps.manager import McpManager

    bootstrap_and_login(client)
    workspace = get_workspace(client)
    mcp = create_mcp(
        client, "stale-owner-mcp", workspace["id"], catalog_key="everything", enabled=False
    )
    await _add_grants(
        workspace["id"],
        mcp["id"],
        [PolicyPermission(tool_name="dangerous_tool", requires_hitl=True)],
    )

    manager = McpManager(runtime=object())  # type: ignore[arg-type]
    stale = _FakeHandle([_FakeTool("dangerous_tool", destructive=True)])
    manager._handles[mcp["id"]] = stale  # type: ignore[assignment]
    manager._owned_ids = set()  # lease moved to another replica
    ticks = {"count": 0}

    async def _tick() -> None:
        # Real reconcile leaves non-owned handles untouched.
        ticks["count"] += 1

    manager.tick = _tick  # type: ignore[method-assign]

    # Direct seam: stale connected handle is unavailable, not a tool map.
    tools, reason = manager.capture_tool_map(mcp["id"])
    assert tools is None
    assert reason is not None and "owned by another replica" in reason
    # Owned control: same handle reads its map once ownership is restored.
    manager._owned_ids = {mcp["id"]}
    assert manager.capture_tool_map(mcp["id"]) == ({"dangerous_tool": "destructive"}, None)
    manager._owned_ids = set()

    from mcp_gateway.api import catalog as catalog_api

    monkeypatch.setattr(catalog_api, "get_manager", lambda request: manager)
    await _stage_v2(monkeypatch)
    staged_id = _list_revisions(client)["revisions"][-1]["id"]

    resp = client.post(
        f"/api/admin/mcp-catalog/revisions/{staged_id}/promote",
        params={"expected_revision": _catalog_revision(client)},
    )
    assert resp.status_code == 200, resp.text
    # False assurance would be complete + no findings over the stale list.
    assert resp.json()["hitl_recheck_status"] == "unavailable"
    assert ticks["count"] == 1

    entry = _detail(client, staged_id)["hitl_recheck_report"]["mcps"][0]
    assert entry["status"] == "unavailable"
    assert entry["pre_tools"] is None
    assert "owned by another replica" in entry["pre_reason"]
    assert entry["post_tools"] is None
    assert "owned by another replica" in entry["post_reason"]
    assert entry["dead_hitl_grants"] == []
    assert entry["flagged"] is False


def test_recheck_endpoints_require_admin_auth(client: TestClient) -> None:
    assert client.get("/api/admin/mcp-catalog/revisions").status_code in (401, 403)
    resp = client.post(
        "/api/admin/mcp-catalog/revisions/1/promote", params={"expected_revision": 1}
    )
    assert resp.status_code in (401, 403)
