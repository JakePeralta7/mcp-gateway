"""Ownership ratchets and behavior tests for the McpLifecycle collaborator (OOP-13 F1)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any

import pytest

from mcp_gateway.db.models import Mcp, Workspace
from mcp_gateway.mcps import leases
from mcp_gateway.mcps.handle import (
    McpHandle,
    McpStatus,
    container_name,
    data_volume_name,
    mcp_slug,
)
from mcp_gateway.mcps.lifecycle import McpLifecycle
from mcp_gateway.runtime_identity import REPLICA_ID

ROOT = Path(__file__).resolve().parents[2]
LIFECYCLE_PATH = ROOT / "src" / "mcp_gateway" / "mcps" / "lifecycle.py"
MANAGER_PATH = ROOT / "src" / "mcp_gateway" / "mcps" / "manager.py"

PRIVATE_MOVED = {"_sweep_orphans", "_tick_loop"}
PUBLIC_DELEGATES = {"reconcile", "tick", "start", "sweep_containers", "shutdown"}
# The connection attempt moved wholesale: the manager keeps only _connect /
# _disconnect as task-installation and teardown seams.
ATTEMPT_MOVED = {"_run", "_watch_connection", "_fail_attempt"}
ATTEMPT_OWNED = {"run_connection", "watch_connection"}


def _methods(path: Path, class_name: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _call_name(node: ast.AST) -> str | None:
    """Name of a ``self._lifecycle.<name>`` call or attribute access."""
    if isinstance(node, (ast.Expr, ast.Return)):
        node = node.value
    expr = node.value if isinstance(node, ast.Await) else node
    func = expr.func if isinstance(expr, ast.Call) else expr
    if not isinstance(func, ast.Attribute) or not isinstance(func.value, ast.Attribute):
        return None
    if func.value.attr != "_lifecycle":
        return None
    return func.attr


def test_lifecycle_owns_the_reconcile_and_start_stop_loop() -> None:
    methods = set(_methods(LIFECYCLE_PATH, "McpLifecycle"))
    assert PRIVATE_MOVED | PUBLIC_DELEGATES <= methods


def test_lifecycle_owns_the_connection_attempt() -> None:
    methods = set(_methods(LIFECYCLE_PATH, "McpLifecycle"))
    assert ATTEMPT_OWNED <= methods


def test_manager_keeps_only_thin_delegates() -> None:
    methods = _methods(MANAGER_PATH, "McpManager")
    assert PRIVATE_MOVED.isdisjoint(methods)
    assert ATTEMPT_MOVED.isdisjoint(methods)
    for name in PUBLIC_DELEGATES:
        fn = methods[name]
        body = [
            s
            for s in fn.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
        ]
        assert len(body) == 1, f"{name} is not a one-statement delegate"
        assert _call_name(body[0]) == name, f"{name} does not delegate to McpLifecycle.{name}"
    started = methods["started"]
    started_body = [
        s
        for s in started.body
        if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
    ]
    assert len(started_body) == 1, "started is not a one-statement delegate"
    assert _call_name(started_body[0]) == "started"


# -- behavior: the fake host mirrors the McpLifecycleHost protocol ----------


class _Runtime:
    """Container-runtime double for the sweep cases."""

    def __init__(self, listed: list[str] | None = None, *, list_error: bool = False) -> None:
        self.listed = listed or []
        self.list_error = list_error
        self.removed: list[str] = []

    async def list_containers(self, prefix: str) -> list[str]:
        if self.list_error:
            raise RuntimeError("docker down")
        return list(self.listed)

    async def remove(self, name: str) -> None:
        self.removed.append(name)


class _FakeHost:
    def __init__(self, runtime: _Runtime | None = None) -> None:
        self._handles: dict[int, McpHandle] = {}
        self._lock = asyncio.Lock()
        self._session_factory: Any = None
        self._owned_ids: set[int] | None = None
        self.runtime = runtime or _Runtime()
        self.connected: list[McpHandle] = []
        self.disconnected: list[tuple[McpHandle, McpStatus, bool]] = []
        self.tools_changed = 0

    def _names(self, mcp: Mcp) -> tuple[str, str, str, str]:
        slug = mcp_slug(mcp.name)
        ws_slug = mcp.workspace.slug if mcp.workspace else ""
        return ws_slug, slug, container_name(ws_slug, slug), data_volume_name(ws_slug, slug)

    def _desired_key(self, mcp: Mcp) -> str:
        return f"desired::{mcp.name}"

    async def _connect(self, handle: McpHandle) -> None:
        self.connected.append(handle)

    async def _disconnect(
        self, handle: McpHandle, status: McpStatus = McpStatus.STOPPED, drop_volume: bool = False
    ) -> None:
        self.disconnected.append((handle, status, drop_volume))

    def _fire_tools_changed(self) -> None:
        self.tools_changed += 1


def _model(*, mcp_id: int = 1, name: str = "mcp", enabled: bool = True) -> Mcp:
    return Mcp(
        id=mcp_id,
        workspace_id=1,
        workspace=Workspace(id=1, name="ws", slug="ws"),
        name=name,
        catalog_key="absent-catalog-key",
        container_json={"image": "example/mcp"},
        env={},
        transport="stdio",
        persistent=False,
        data_path=None,
        enabled=enabled,
    )


def _handle(host: _FakeHost, mcp: Mcp) -> McpHandle:
    ws_slug, slug, cname, volume = host._names(mcp)
    return McpHandle(
        mcp=mcp,
        slug=slug,
        ws_slug=ws_slug,
        container_name=cname,
        volume_name=volume,
        desired_key=host._desired_key(mcp),
    )


def test_reconcile_connects_a_new_owned_mcp() -> None:
    host = _FakeHost()
    mcp = _model()
    lifecycle = McpLifecycle(host)

    asyncio.run(lifecycle.reconcile([mcp], owned_ids={mcp.id}))

    handle = host._handles[mcp.id]
    assert (handle.ws_slug, handle.slug, handle.container_name, handle.volume_name) == (
        host._names(mcp)
    )
    assert handle.desired_key == host._desired_key(mcp)
    assert host.connected == [handle]
    assert host.tools_changed == 1


def test_reconcile_leaves_a_non_owned_handle_untouched() -> None:
    host = _FakeHost()
    mcp = _model(enabled=False)
    handle = _handle(host, mcp)
    host._handles[mcp.id] = handle

    asyncio.run(McpLifecycle(host).reconcile([mcp], owned_ids=set()))

    assert host._handles[mcp.id] is handle
    assert host.connected == []
    assert host.disconnected == []


def test_reconcile_disabling_stops_without_dropping_the_volume() -> None:
    host = _FakeHost()
    mcp = _model(enabled=False)
    handle = _handle(host, mcp)
    host._handles[mcp.id] = handle

    asyncio.run(McpLifecycle(host).reconcile([mcp], owned_ids={mcp.id}))

    assert host.disconnected == [(handle, McpStatus.STOPPED, False)]
    assert mcp.id not in host._handles


def test_reconcile_a_deleted_row_drops_the_volume() -> None:
    host = _FakeHost()
    mcp = _model()
    handle = _handle(host, mcp)
    host._handles[mcp.id] = handle

    asyncio.run(McpLifecycle(host).reconcile([], owned_ids={mcp.id}))

    assert host.disconnected == [(handle, McpStatus.STOPPED, True)]
    assert mcp.id not in host._handles


def test_reconcile_a_desired_key_change_marks_failed_and_refreshes_names() -> None:
    host = _FakeHost()
    old = _model(name="old-name")
    handle = _handle(host, old)
    host._handles[old.id] = handle
    renamed = _model(name="renamed")

    asyncio.run(McpLifecycle(host).reconcile([renamed], owned_ids={renamed.id}))

    assert host.disconnected == [(handle, McpStatus.FAILED, False)]
    ws_slug, slug, cname, _ = host._names(renamed)
    assert handle.mcp is renamed
    assert (handle.ws_slug, handle.slug, handle.container_name) == (ws_slug, slug, cname)
    assert handle.desired_key == host._desired_key(renamed)
    assert handle.reconnect_at == 0.0


def test_reconcile_reconnects_a_failed_handle_past_its_deadline() -> None:
    host = _FakeHost()
    mcp = _model()
    handle = _handle(host, mcp)
    handle.mark_failed()
    handle.reconnect_at = 0.0
    host._handles[mcp.id] = handle

    asyncio.run(McpLifecycle(host).reconcile([mcp], owned_ids={mcp.id}))

    assert host.connected == [handle]
    assert host.disconnected == []


def test_sweep_containers_removes_only_stale_prefixed_names() -> None:
    runtime = _Runtime(["mcp-gw-ws-keep", "mcp-gw-ws-orphan", "unrelated"])
    host = _FakeHost(runtime)

    asyncio.run(McpLifecycle(host).sweep_containers({"mcp-gw-ws-keep"}))

    assert runtime.removed == ["mcp-gw-ws-orphan"]


def test_sweep_containers_swallows_a_runtime_list_error() -> None:
    runtime = _Runtime(list_error=True)
    host = _FakeHost(runtime)

    asyncio.run(McpLifecycle(host).sweep_containers({"mcp-gw-ws-keep"}))

    assert runtime.removed == []


def test_start_is_idempotent_and_shutdown_tears_down_owned_handles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _FakeHost()
    host._session_factory = object()
    mcp_a = _model(mcp_id=1)
    mcp_b = _model(mcp_id=2)
    handle_a = _handle(host, mcp_a)
    handle_b = _handle(host, mcp_b)
    host._handles = {mcp_a.id: handle_a, mcp_b.id: handle_b}
    lifecycle = McpLifecycle(host)

    ticks: list[int] = []
    sweeps: list[int] = []
    owned_calls: list[tuple[Any, list[int], str]] = []
    released: list[tuple[Any, str]] = []

    async def _tick() -> None:
        ticks.append(1)

    async def _sweep_orphans() -> None:
        sweeps.append(1)

    async def _owned_now(factory: Any, ids: list[int], owner: str) -> set[int]:
        owned_calls.append((factory, list(ids), owner))
        return {mcp_a.id}

    async def _release_all(factory: Any, owner: str) -> None:
        released.append((factory, owner))

    monkeypatch.setattr(lifecycle, "tick", _tick)
    monkeypatch.setattr(lifecycle, "_sweep_orphans", _sweep_orphans)
    monkeypatch.setattr(leases, "owned_now", _owned_now)
    monkeypatch.setattr(leases, "release_all", _release_all)

    async def _scenario() -> None:
        await lifecycle.start()
        await lifecycle.start()
        assert lifecycle.started is True
        assert ticks == [1]
        assert sweeps == [1]
        task = lifecycle._tick_task
        assert task is not None
        # Let the tick task enter its interval sleep before cancelling it,
        # so shutdown joins a started coroutine (no never-awaited warning).
        await asyncio.sleep(0)
        await lifecycle.shutdown()
        assert task.cancelled()
        assert lifecycle.started is False
        assert host._owned_ids == set()

    asyncio.run(_scenario())

    assert host.disconnected == [(handle_a, McpStatus.STOPPED, False)]
    assert owned_calls == [(host._session_factory, [mcp_a.id, mcp_b.id], REPLICA_ID)]
    assert released == [(host._session_factory, REPLICA_ID)]
