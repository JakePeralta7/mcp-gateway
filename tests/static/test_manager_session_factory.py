"""McpManager receives its DB session factory by injection (OOP-13 F1).

Service-free: no database, Docker or network. The fakes record which
factory each persistence-touching method uses, so the process-global
``mcp_gateway.db.session.session_factory`` cannot silently come back.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any

import pytest

from mcp_gateway.db.models import Mcp, Workspace
from mcp_gateway.mcps.diagnostics import McpDiagnostic
from mcp_gateway.mcps.lifecycle import McpLifecycle
from mcp_gateway.mcps.manager import McpManager

_REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeFactory:
    """Session-factory double: counts opens, never touches a database."""

    def __init__(self) -> None:
        self.opens = 0

    def __call__(self) -> Any:
        self.opens += 1
        return _FakeSession()


class _FakeSession:
    async def __aenter__(self) -> Any:
        return _FakeDb()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _FakeDb:
    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return _Rows()


class _Rows:
    def scalars(self) -> _Rows:
        return self

    def all(self) -> list[Any]:
        return []


class _Runtime:
    def __init__(self) -> None:
        self.removed_volumes: list[str] = []

    async def remove_volume(self, name: str) -> None:
        self.removed_volumes.append(name)


def _model(*, persistent: bool = True) -> Mcp:
    return Mcp(
        id=1,
        workspace_id=1,
        workspace=Workspace(id=1, name="ws", slug="ws"),
        name="mcp",
        catalog_key="absent-catalog-key",
        container_json={"image": "example/mcp"},
        env={},
        transport="stdio",
        persistent=persistent,
        data_path="/data" if persistent else None,
        enabled=True,
    )


def _diagnostic() -> McpDiagnostic:
    return McpDiagnostic(code="run_failed", message="boom", phase="run")


def test_tick_opens_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _FakeFactory()
    manager = McpManager(runtime=_Runtime(), session_factory=factory)  # type: ignore[arg-type]
    recorded: list[Any] = []

    async def _acquire_many(used: Any, ids: Any, owner: str) -> set[int]:
        recorded.append(used)
        return set()

    async def _reconcile(self: McpLifecycle, mcps: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.acquire_many", _acquire_many)
    monkeypatch.setattr(McpLifecycle, "reconcile", _reconcile)

    asyncio.run(manager.tick())

    assert factory.opens == 1
    assert recorded == [factory]


def test_tick_without_a_factory_raises() -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="session_factory is not configured"):
        asyncio.run(manager.tick())


def test_shutdown_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _FakeFactory()
    manager = McpManager(runtime=_Runtime(), session_factory=factory)  # type: ignore[arg-type]
    recorded: list[tuple[str, Any]] = []

    async def _owned_now(used: Any, ids: Any, owner: str) -> set[int]:
        recorded.append(("owned_now", used))
        return set()

    async def _release_all(used: Any, owner: str) -> None:
        recorded.append(("release_all", used))

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.owned_now", _owned_now)
    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.release_all", _release_all)

    asyncio.run(manager.shutdown())

    assert recorded == [("owned_now", factory), ("release_all", factory)]


def test_shutdown_without_a_factory_skips_lease_access(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    calls: list[str] = []

    async def _owned_now(*args: Any, **kwargs: Any) -> set[int]:
        calls.append("owned_now")
        raise AssertionError("owned_now must not be called without a factory")

    async def _release_all(*args: Any, **kwargs: Any) -> None:
        calls.append("release_all")
        raise AssertionError("release_all must not be called without a factory")

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.owned_now", _owned_now)
    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.release_all", _release_all)

    asyncio.run(manager.shutdown())

    assert calls == []


def test_reconnect_acquires_the_lease_through_the_injected_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _FakeFactory()
    manager = McpManager(runtime=_Runtime(), session_factory=factory)  # type: ignore[arg-type]
    recorded: list[Any] = []

    async def _try_acquire(used: Any, mcp_id: int, owner: str) -> bool:
        recorded.append(used)
        return True

    async def _connect(self: McpManager, handle: Any) -> None:
        return None

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.try_acquire", _try_acquire)
    monkeypatch.setattr(McpManager, "_connect", _connect)

    asyncio.run(manager.reconnect(_model()))

    assert recorded == [factory]


def test_reconnect_without_a_factory_skips_the_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]
    calls: list[str] = []

    async def _try_acquire(*args: Any, **kwargs: Any) -> bool:
        calls.append("try_acquire")
        raise AssertionError("try_acquire must not be called without a factory")

    async def _connect(self: McpManager, handle: Any) -> None:
        return None

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.try_acquire", _try_acquire)
    monkeypatch.setattr(McpManager, "_connect", _connect)

    asyncio.run(manager.reconnect(_model()))

    assert calls == []


def test_delete_runtime_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _FakeFactory()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime, session_factory=factory)  # type: ignore[arg-type]
    recorded: list[Any] = []

    async def _try_acquire(used: Any, mcp_id: int, owner: str) -> bool:
        recorded.append(used)
        return True

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.try_acquire", _try_acquire)

    asyncio.run(manager.delete_runtime(_model()))

    assert recorded == [factory]
    assert runtime.removed_volumes


def test_record_event_uses_the_injected_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _FakeFactory()
    manager = McpManager(runtime=_Runtime(), session_factory=factory)  # type: ignore[arg-type]
    recorded: list[Any] = []

    async def _run(used: Any, fn: Any, **kwargs: Any) -> None:
        recorded.append(used)

    monkeypatch.setattr("mcp_gateway.mcps.manager.run_with_fresh_session", _run)

    asyncio.run(
        manager._record_event(
            mcp_id=1,
            operation="start",
            diagnostic=_diagnostic(),
            started_at=None,
            finished_at=None,
        )
    )

    assert recorded == [factory]


def test_record_event_without_a_factory_is_a_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = McpManager(runtime=_Runtime())  # type: ignore[arg-type]

    async def _run(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("run_with_fresh_session must not be called without a factory")

    monkeypatch.setattr("mcp_gateway.mcps.manager.run_with_fresh_session", _run)

    asyncio.run(
        manager._record_event(
            mcp_id=1,
            operation="start",
            diagnostic=_diagnostic(),
            started_at=None,
            finished_at=None,
        )
    )


def test_two_managers_keep_their_own_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    factory_a = _FakeFactory()
    factory_b = _FakeFactory()
    manager_a = McpManager(runtime=_Runtime(), session_factory=factory_a)  # type: ignore[arg-type]
    manager_b = McpManager(runtime=_Runtime(), session_factory=factory_b)  # type: ignore[arg-type]
    recorded: list[Any] = []

    async def _try_acquire(used: Any, mcp_id: int, owner: str) -> bool:
        recorded.append(used)
        return True

    async def _connect(self: McpManager, handle: Any) -> None:
        return None

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.try_acquire", _try_acquire)
    monkeypatch.setattr(McpManager, "_connect", _connect)

    asyncio.run(manager_a.reconnect(_model()))
    asyncio.run(manager_b.reconnect(_model()))

    assert recorded == [factory_a, factory_b]


def test_manager_module_does_not_import_the_process_global_session() -> None:
    tree = ast.parse(
        (_REPO_ROOT / "src" / "mcp_gateway" / "mcps" / "manager.py").read_text(encoding="utf-8")
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "mcp_gateway.db.session", "manager.py imports db.session"
            assert not (
                node.module == "mcp_gateway.db"
                and any(alias.name == "session" for alias in node.names)
            ), "manager.py does a from mcp_gateway.db import session"
        elif isinstance(node, ast.Import):
            assert not any(alias.name == "mcp_gateway.db.session" for alias in node.names), (
                "manager.py imports mcp_gateway.db.session"
            )
        elif isinstance(node, ast.Name):
            assert node.id != "db_session", "manager.py still names db_session"


def test_create_app_passes_the_session_factory_to_the_manager() -> None:
    tree = ast.parse((_REPO_ROOT / "src" / "mcp_gateway" / "main.py").read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "McpManager"
    ]
    assert len(calls) == 1, f"expected one McpManager(...) call, found {len(calls)}"
    keywords = {keyword.arg for keyword in calls[0].keywords}
    assert "session_factory" in keywords, f"McpManager keywords: {sorted(keywords)}"
