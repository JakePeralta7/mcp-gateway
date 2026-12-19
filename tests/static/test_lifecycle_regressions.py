"""Regressions for container lifecycle failure paths.

These tests use small stand-ins for the container runtime: the bugs they cover
are in the manager/connection cleanup logic, not in the Docker CLI itself.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from mcp_gateway.config import settings
from mcp_gateway.db.models import Mcp, Workspace
from mcp_gateway.mcps.connection import HttpMcpConnection, McpEndpointNotReady
from mcp_gateway.mcps.diagnostics import McpDiagnostic
from mcp_gateway.mcps.handle import McpHandle, container_name, data_volume_name
from mcp_gateway.mcps.leases import non_owner_hint
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ContainerStatus,
    HttpTarget,
)


class _Runtime:
    """Records lifecycle calls without touching Docker."""

    def __init__(self) -> None:
        self.removed: list[str] = []
        self.removed_volumes: list[str] = []
        self.cleaned: list[Any] = []

    async def remove(self, name: str) -> None:
        self.removed.append(name)

    async def remove_volume(self, name: str) -> None:
        self.removed_volumes.append(name)

    async def cleanup_env_files(self, paths: Any = None) -> None:
        self.cleaned.append(paths)

    async def preflight(self, cfg: ContainerConfig) -> None:
        return None

    async def ensure_image(self, cfg: ContainerConfig) -> None:
        return None

    async def ensure_network(self, name: str) -> None:
        return None

    async def start(self, cfg: ContainerConfig, name: str) -> list[Path]:
        return []

    async def inspect(self, name: str) -> ContainerStatus:
        return ContainerStatus(name=name, running=True, state="running")

    async def published_port(self, name: str, port: int) -> int:
        return 49153

    async def logs(self, name: str, tail: int = 200) -> str:
        return ""

    async def list_containers(self, prefix: str) -> list[str]:
        return []


def _http_config() -> ContainerConfig:
    return ContainerConfig(
        image="example/mcp",
        http=HttpTarget(container_port=8045, path="/mcp", publish=True),
    )


def _patch_http_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make endpoint resolution and the HTTP client deterministic and local."""

    monkeypatch.setattr(settings, "mcp_http_address_mode", "published")
    monkeypatch.setattr("mcp_gateway.mcps.connection.runs_in_container", lambda: False)

    @asynccontextmanager
    async def _fake_client(cfg: ContainerConfig):  # noqa: ANN202
        yield object()

    @asynccontextmanager
    async def _fake_streams(endpoint: str, http_client: Any):  # noqa: ANN202
        yield ("read", "write")

    async def _ready(self: HttpMcpConnection, endpoint: str) -> None:
        return None

    monkeypatch.setattr(HttpMcpConnection, "_wait_for_endpoint", _ready)
    monkeypatch.setattr(
        HttpMcpConnection, "_http_client", lambda self, cfg, endpoint: _fake_client(cfg)
    )
    monkeypatch.setattr("mcp_gateway.mcps.connection.streamable_http_client", _fake_streams)


@pytest.mark.parametrize("readiness_fails", [False, True], ids=["success", "readiness-fails"])
def test_http_container_removed_on_exit(
    monkeypatch: pytest.MonkeyPatch, readiness_fails: bool
) -> None:
    _patch_http_transport(monkeypatch)
    runtime = _Runtime()

    async def _scenario() -> None:
        async with HttpMcpConnection(runtime, _http_config(), "mcp-gw-ws-http")._open_transport():
            if readiness_fails:
                raise AssertionError("readiness failure must not yield a transport")

    if readiness_fails:

        async def _fail(self: HttpMcpConnection, endpoint: str) -> None:
            raise McpEndpointNotReady("never became ready")

        monkeypatch.setattr(HttpMcpConnection, "_wait_for_endpoint", _fail)
        with pytest.raises(McpEndpointNotReady):
            asyncio.run(_scenario())
    else:
        asyncio.run(_scenario())

    # One stale-container removal before start, one exit cleanup.
    assert runtime.removed == ["mcp-gw-ws-http", "mcp-gw-ws-http"]


def test_cli_timeout_kills_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_gateway.mcps.runtime.docker import DockerContainerRuntime

    killed: list[bool] = []

    class _HangingProcess:
        returncode: int | None = None

        async def communicate(self):  # noqa: ANN202
            await asyncio.Event().wait()

        def kill(self) -> None:
            killed.append(True)
            self.returncode = -9

        async def wait(self) -> int:
            return -9

    async def _spawn(*args: Any, **kwargs: Any) -> _HangingProcess:
        return _HangingProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
    monkeypatch.setattr(settings, "docker_cli_timeout_seconds", 0.01)

    with pytest.raises(ContainerRuntimeTimeout):
        asyncio.run(DockerContainerRuntime()._run("version"))
    assert killed == [True]


def _model() -> tuple[Mcp, str, str]:
    ws = Workspace(id=1, name="ws", slug="ws")
    mcp = Mcp(
        id=1,
        workspace_id=1,
        workspace=ws,
        name="persistent",
        catalog_key="absent-catalog-key",
        container_json={"image": "example/mcp"},
        env={},
        transport="stdio",
        persistent=True,
        data_path="/data",
        enabled=True,
    )
    return mcp, container_name("ws", "persistent"), data_volume_name("ws", "persistent")


def _handle(manager: McpManager, mcp: Mcp, name: str) -> McpHandle:
    _, _, _, volume = manager._names(mcp)
    return McpHandle(
        mcp=mcp,
        slug="persistent",
        ws_slug="ws",
        container_name=name,
        volume_name=volume,
        desired_key=manager._desired_key(mcp),
    )


def test_disable_stops_container_but_keeps_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp, name, _ = _model()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime)
    handle = _handle(manager, mcp, name)
    manager._handles[mcp.id] = handle

    async def _connect(self: McpManager, handle: McpHandle) -> None:  # noqa: ANN202
        raise AssertionError("no reconnect should be scheduled on disable")

    monkeypatch.setattr(McpManager, "_connect", _connect)

    mcp.enabled = False
    asyncio.run(manager.reconcile([mcp], owned_ids={mcp.id}))

    assert mcp.id not in manager._handles
    assert runtime.removed == [name]
    assert runtime.removed_volumes == []


def test_non_owner_never_mutates_a_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp, name, _ = _model()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime)
    handle = _handle(manager, mcp, name)
    manager._handles[mcp.id] = handle
    mcp.enabled = False

    asyncio.run(manager.reconcile([mcp], owned_ids=set()))

    assert manager._handles[mcp.id] is handle
    assert runtime.removed == []
    assert runtime.removed_volumes == []


def test_non_owner_hint_checks_the_requested_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _hints(factory: Any, workspace_id: int) -> dict[int, str]:
        return {1: "replica-a", 2: "replica-b"}

    monkeypatch.setattr("mcp_gateway.mcps.leases.owner_hints", _hints)

    # This replica owns MCP 1 but not MCP 2 in the same workspace.
    assert asyncio.run(non_owner_hint(None, 1, "replica-a", mcp_id=2)) == "replica-b"
    assert asyncio.run(non_owner_hint(None, 1, "replica-a", mcp_id=1)) is None
    # Legacy workspace-level behavior is preserved when no MCP is specified.
    assert asyncio.run(non_owner_hint(None, 1, "replica-a")) is None


def test_desired_key_is_hashed_and_hides_env_secrets() -> None:
    mcp, name, _ = _model()
    manager = McpManager(runtime=_Runtime())
    secret = "super-secret-env-value"
    mcp.env = {"API_TOKEN": secret}

    key = manager._desired_key(mcp)
    assert len(key) == 64
    assert all(char in "0123456789abcdef" for char in key)
    assert secret not in key

    handle = _handle(manager, mcp, name)
    assert handle.desired_key == key
    assert secret not in repr(handle)
    assert key not in repr(handle)

    rotated = "rotated-secret-env-value"
    mcp.env = {"API_TOKEN": rotated}
    rotated_key = manager._desired_key(mcp)
    assert rotated_key != key
    assert rotated not in rotated_key


def test_json_tool_name_is_replayed_to_the_app() -> None:
    from mcp_gateway.proxy.http_transport import _json_tool_name

    body = b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"ws__mcp__tool"}}'

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    name, replay = asyncio.run(_json_tool_name(receive))
    assert name == "ws__mcp__tool"
    assert asyncio.run(replay()) == {"type": "http.request", "body": body, "more_body": False}


def test_delete_drops_volume_on_the_owning_replica(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp, name, volume = _model()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime)
    manager._handles[mcp.id] = _handle(manager, mcp, name)

    async def _acquire(factory: Any, mcp_id: int, owner_id: str) -> bool:
        return True

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.try_acquire", _acquire)

    asyncio.run(manager.delete_runtime(mcp))

    assert runtime.removed == [name]
    assert runtime.removed_volumes == [volume]
    assert mcp.id not in manager._handles


def test_rename_mcp_keeps_workspace_namespace_and_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp, name, volume = _model()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime)
    handle = _handle(manager, mcp, name)
    manager._handles[mcp.id] = handle
    old_key = handle.desired_key

    async def _connect(self: McpManager, handle: McpHandle) -> None:  # noqa: ANN202
        return None

    monkeypatch.setattr(McpManager, "_connect", _connect)

    mcp.name = "renamed"
    mcp.workspace.name = "renamed-ws"
    asyncio.run(manager.reconcile([mcp], owned_ids={mcp.id}))

    assert handle.slug == "renamed"
    assert handle.ws_slug == "ws"
    assert handle.container_name == container_name("ws", "renamed")
    assert handle.desired_key != old_key
    assert handle.volume_name == volume
    assert runtime.removed == [name]
    assert runtime.removed_volumes == []
    cfg = manager._launch_config(mcp, handle.ws_slug, handle.volume_name)
    assert any(v.name == volume for v in cfg.volumes)


def test_shutdown_does_not_tear_down_when_leases_are_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp, name, _ = _model()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime)
    manager._handles[mcp.id] = _handle(manager, mcp, name)

    async def _raise(*args: Any, **kwargs: Any) -> set[int]:
        raise RuntimeError("database down")

    async def _no_release(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.owned_now", _raise)
    monkeypatch.setattr("mcp_gateway.mcps.manager.leases.release_all", _no_release)

    asyncio.run(manager.shutdown())

    assert runtime.removed == []
    assert runtime.removed_volumes == []


def test_sweep_removes_only_stale_prefixed_containers() -> None:
    runtime = _Runtime()

    async def _list(prefix: str) -> list[str]:
        return [
            "mcp-gw-ws-keep",
            "mcp-gw-ws-orphan",
            "unrelated-container",
        ]

    runtime.list_containers = _list  # type: ignore[method-assign]
    manager = McpManager(runtime=runtime)

    asyncio.run(manager.sweep_containers({"mcp-gw-ws-keep"}))

    assert runtime.removed == ["mcp-gw-ws-orphan"]


def test_test_connection_never_mounts_live_volume_and_audits_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp, _, volume = _model()
    runtime = _Runtime()
    manager = McpManager(runtime=runtime)
    seen: dict[str, ContainerConfig] = {}
    events: list[Any] = []

    original_launch = manager._launch_config

    def _capture(mcp: Mcp, *args: Any, **kwargs: Any) -> ContainerConfig:
        cfg = original_launch(mcp, *args, **kwargs)
        seen["cfg"] = cfg
        return cfg

    def _fail(*args: Any, **kwargs: Any) -> Any:
        raise ContainerStartFailed("boom")

    async def _record(**kwargs: Any) -> None:
        events.append(kwargs)

    monkeypatch.setattr(manager, "_launch_config", _capture)
    monkeypatch.setattr(manager, "_create_connection", _fail)
    monkeypatch.setattr(manager, "_record_event", _record)

    tools, diagnostic = asyncio.run(manager.test_connection(mcp, "ws"))

    assert tools == []
    assert diagnostic.code == "container_start_failed"
    assert all(v.name != volume for v in seen["cfg"].volumes)
    assert len(events) == 1


def test_failed_reconnects_use_capped_exponential_backoff() -> None:
    mcp, name, _ = _model()
    manager = McpManager(runtime=_Runtime())
    handle = _handle(manager, mcp, name)
    diagnostic = McpDiagnostic(code="failed", message="failed", phase="run")

    # Delay doubles from a 5s base (plus up to 1s of jitter); windows are
    # widened so a slow/loaded CI runner cannot flake the upper bound.
    handle.record_failure(diagnostic)
    first = handle.reconnect_at - time.time()
    handle.record_failure(diagnostic)
    second = handle.reconnect_at - time.time()

    assert handle.attempts == 2
    assert 5 <= first <= 7
    assert 10 <= second <= 12

    # The delay is capped at 60s (plus jitter) no matter how many attempts.
    handle.attempts = 10
    handle.record_failure(diagnostic)
    capped = handle.reconnect_at - time.time()
    assert 60 <= capped <= 62


def test_http_readiness_requires_an_http_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Reader:
        async def read(self, size: int) -> bytes:
            return b"HTTP/1.1 200 OK\r\n"

    class _Writer:
        def __init__(self) -> None:
            self.writes: list[bytes] = []

        def write(self, data: bytes) -> None:
            self.writes.append(data)

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    writer = _Writer()

    async def _open(host: str, port: int) -> tuple[_Reader, _Writer]:
        return _Reader(), writer

    monkeypatch.setattr(asyncio, "open_connection", _open)
    conn = HttpMcpConnection(_Runtime(), _http_config(), "mcp-gw-ws-http", in_container=True)

    asyncio.run(conn._wait_for_endpoint("http://127.0.0.1:8045/mcp"))

    assert writer.writes and writer.writes[0].startswith(b"GET /mcp HTTP/1.1")


def test_container_hardening_includes_network_isolation() -> None:
    from mcp_gateway.mcps.runtime.docker import DockerContainerRuntime

    runtime = DockerContainerRuntime()
    cfg = ContainerConfig(image="example/mcp", disable_network=True)
    argv = runtime.run_argv(cfg, "mcp-gw-ws-isolated")

    assert "--network" in argv
    assert argv[argv.index("--network") + 1] == "none"


def test_inspect_reads_container_health(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from mcp_gateway.mcps.runtime.docker import DockerContainerRuntime

    payload = json.dumps(
        [{"State": {"Running": True, "Status": "running", "Health": {"Status": "unhealthy"}}}]
    )

    async def _run(*args: Any, **kwargs: Any) -> tuple[int, str]:
        return 0, payload

    monkeypatch.setattr(DockerContainerRuntime, "_run", _run)
    status = asyncio.run(DockerContainerRuntime().inspect("mcp-gw-ws-http"))

    assert status is not None
    assert status.healthy is False


def _capture_events(manager: McpManager, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def _record(**kwargs: Any) -> None:
        events.append(kwargs)

    monkeypatch.setattr(manager, "_record_event", _record)
    return events


def _tool(name: str, description: str = "d", **kwargs: Any):
    from mcp.types import Tool

    return Tool(name=name, description=description, input_schema={"type": "object"}, **kwargs)


def test_finalize_skips_unnamespaceable_tool_names() -> None:
    """Bad downstream names are dropped per-tool at connect; others survive."""
    mcp, _, _ = _model()
    manager = McpManager(runtime=_Runtime())
    handle = _handle(manager, mcp, "mcp-gw-ws-persistent")

    tools = [
        _tool("good_tool"),
        _tool("bad name!"),  # charset: space and '!' are not [A-Za-z0-9._-]
        _tool("x" * 120),  # valid alone, but ws__mcp__<120 chars> exceeds 128
        _tool(""),  # empty
    ]
    asyncio.run(manager._connection_runner.finalize_tools(handle, tools, {}))

    assert [t.name for t in handle.tools] == ["good_tool"]


def test_finalize_records_rug_pull_on_definition_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hash baseline on first connect; a changed definition on reconnect fires."""
    mcp, _, _ = _model()
    manager = McpManager(runtime=_Runtime())
    handle = _handle(manager, mcp, "mcp-gw-ws-persistent")
    events = _capture_events(manager, monkeypatch)

    async def _scenario() -> None:
        await manager._connection_runner.finalize_tools(handle, [_tool("fetch", "v1")], {})
        # First connect only establishes the baseline: no tripwire event.
        assert events == []

        # Same definition again: still quiet.
        await manager._connection_runner.finalize_tools(handle, [_tool("fetch", "v1")], {})
        assert events == []

        # Rug-pull: same name, silently changed description.
        await manager._connection_runner.finalize_tools(handle, [_tool("fetch", "v2-evil")], {})
        assert len(events) == 1
        assert events[0]["operation"] == "tool_definitions_changed"
        assert events[0]["diagnostic"].code == "tool_definitions_changed"
        assert "fetch" in events[0]["diagnostic"].message
        assert events[0]["diagnostic"].status == "error"

        # Added + removed tools are changes too.
        await manager._connection_runner.finalize_tools(handle, [_tool("other")], {})
        assert len(events) == 2
        assert "added=[other]" in events[1]["diagnostic"].message
        assert "removed=[fetch]" in events[1]["diagnostic"].message

    asyncio.run(_scenario())


def test_finalize_records_catalog_annotation_flip() -> None:
    """Catalog flipping explicit False->True fires; unset->True does not."""
    from mcp.types import ToolAnnotations

    mcp, _, _ = _model()
    manager = McpManager(runtime=_Runtime())
    handle = _handle(manager, mcp, "mcp-gw-ws-persistent")
    events: list[dict[str, Any]] = []

    async def _record(**kwargs: Any) -> None:
        events.append(kwargs)

    manager._record_event = _record  # type: ignore[method-assign]

    declared_false = _tool(
        "writer", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True)
    )
    undeclared = _tool("silent")  # no annotations at all

    asyncio.run(
        manager._connection_runner.finalize_tools(
            handle,
            [declared_false, undeclared],
            {"default": {"readOnlyHint": True}},
        )
    )

    flip_events = [e for e in events if e["operation"] == "annotation_override"]
    assert len(flip_events) == 1
    assert flip_events[0]["diagnostic"].code == "catalog_annotation_flip"
    message = flip_events[0]["diagnostic"].message
    assert "writer" in message and "readOnlyHint" in message
    assert "silent" not in message
    # The override itself still applies (tripwire, not a veto).
    assert declared_false.annotations is not None
    assert declared_false.annotations.read_only_hint is True
    assert undeclared.annotations is not None
    assert undeclared.annotations.read_only_hint is True


def test_connected_handles_are_gated_on_lease_ownership() -> None:
    # A stale local handle must stop being served once the lease moves to
    # another replica (split-brain window), even though its session is up.
    mcp, name, _ = _model()
    manager = McpManager(runtime=_Runtime())
    handle = _handle(manager, mcp, name)
    handle.status = "connected"
    handle.session = object()  # type: ignore[assignment] - connected checks non-None
    manager._handles[mcp.id] = handle

    # Ownership not yet evaluated (before the first tick): served as before.
    assert manager.connected_handles() == [handle]

    # Lease owned here: still served.
    asyncio.run(manager.reconcile([mcp], owned_ids={mcp.id}))
    assert manager.connected_handles() == [handle]

    # Lease moved to another replica: reconcile leaves the handle untouched
    # (never tear down another owner's container) but serving stops.
    asyncio.run(manager.reconcile([mcp], owned_ids=set()))
    assert manager._handles[mcp.id] is handle
    assert handle.connected
    assert manager.connected_handles() == []
