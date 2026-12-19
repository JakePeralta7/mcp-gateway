"""Service-free tests for manager-owned runtime access.

Routers must never reach into ``manager.runtime``; the manager exposes
pull-image and container-logs operations and translates adapter errors into
domain errors. These tests use a fake runtime (no Docker).
"""

from __future__ import annotations

import asyncio

import pytest

from mcp_gateway.db.models import Mcp, Workspace
from mcp_gateway.mcps.catalog import get_catalog
from mcp_gateway.mcps.errors import McpImagePullFailed, McpImageUnavailable
from mcp_gateway.mcps.handle import McpHandle
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ImageNotAvailable,
    ImagePullFailed,
)


class _Runtime:
    def __init__(self, *, ensure_error: Exception | None = None) -> None:
        self.ensure_calls: list[ContainerConfig] = []
        self.log_calls: list[tuple[str, int]] = []
        self.removed: list[str] = []
        self._ensure_error = ensure_error

    async def remove(self, name: str) -> None:
        self.removed.append(name)

    async def ensure_image(self, cfg: ContainerConfig) -> None:
        self.ensure_calls.append(cfg)
        if self._ensure_error is not None:
            raise self._ensure_error

    async def logs(self, name: str, tail: int = 200) -> str:
        self.log_calls.append((name, tail))
        return f"logs for {name} (tail={tail})"


def _row() -> Mcp:
    workspace = Workspace(id=1, name="ws", slug="ws")
    return Mcp(
        id=1,
        workspace_id=1,
        workspace=workspace,
        name="memory",
        catalog_key="memory",
        container_json={"image": "snapshot/other"},
        env={},
        transport="stdio",
        persistent=False,
        data_path=None,
        enabled=True,
    )


def _manager(runtime: _Runtime | None = None) -> tuple[McpManager, _Runtime]:
    fake = runtime or _Runtime()
    return McpManager(runtime=fake), fake  # type: ignore[arg-type]


def _handle(manager: McpManager, row: Mcp, name: str = "mcp-gw-ws-memory") -> McpHandle:
    handle = McpHandle(mcp=row, slug="memory", ws_slug="ws", container_name=name)
    manager._handles[row.id] = handle
    return handle


def test_pull_image_forces_always_and_returns_catalog_image() -> None:
    manager, runtime = _manager()
    entry = get_catalog("memory")
    assert entry is not None

    image = asyncio.run(manager.pull_image(_row()))

    assert image == entry.image
    assert len(runtime.ensure_calls) == 1
    assert runtime.ensure_calls[0].image == entry.image
    assert runtime.ensure_calls[0].pull_policy == "always"


def test_pull_image_translates_image_not_available() -> None:
    manager, _ = _manager(_Runtime(ensure_error=ImageNotAvailable()))

    with pytest.raises(McpImageUnavailable) as info:
        asyncio.run(manager.pull_image(_row()))

    assert isinstance(info.value.__cause__, ImageNotAvailable)


def test_pull_image_translates_image_pull_failed() -> None:
    manager, _ = _manager(_Runtime(ensure_error=ImagePullFailed()))

    with pytest.raises(McpImagePullFailed) as info:
        asyncio.run(manager.pull_image(_row()))

    assert isinstance(info.value.__cause__, ImagePullFailed)


def test_disconnect_tolerates_task_group_teardown_noise() -> None:
    """anyio wraps cancellation in a BaseExceptionGroup; teardown ignores it."""
    manager, runtime = _manager()

    async def scenario() -> McpHandle:
        handle = _handle(manager, _row())

        async def boom() -> None:
            raise BaseExceptionGroup("teardown", [asyncio.CancelledError()])

        handle._task = asyncio.create_task(boom())
        await asyncio.wait({handle._task})  # let it finish with the exception group
        await manager._disconnect(handle)
        return handle

    handle = asyncio.run(scenario())

    assert handle.status == "stopped"
    assert runtime.removed == ["mcp-gw-ws-memory"]


def test_container_logs_without_handle_returns_empty_and_skips_runtime() -> None:
    manager, runtime = _manager()

    assert asyncio.run(manager.container_logs(1)) == ""
    assert runtime.log_calls == []


def test_container_logs_without_container_name_returns_empty() -> None:
    manager, runtime = _manager()
    _handle(manager, _row(), name="")

    assert asyncio.run(manager.container_logs(1)) == ""
    assert runtime.log_calls == []


@pytest.mark.parametrize(("tail", "expected"), [(0, 1), (-5, 1), (200, 200), (9999, 5000)])
def test_container_logs_clamps_tail(tail: int, expected: int) -> None:
    manager, runtime = _manager()
    _handle(manager, _row())

    logs = asyncio.run(manager.container_logs(1, tail=tail))

    assert logs == f"logs for mcp-gw-ws-memory (tail={expected})"
    assert runtime.log_calls == [("mcp-gw-ws-memory", expected)]
