"""Characterization tests for the connection attempt owned by McpLifecycle.

``_run``/``_watch_connection`` moved out of ``McpManager`` into the lifecycle
split; these tests pin the attempt's observable behavior (connect
finalisation, deliberate stop, unexpected exit, launch-config failure) with a
fake host -- no Docker, DB or network.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_gateway.config import settings
from mcp_gateway.db.models import Mcp, Workspace
from mcp_gateway.mcps.diagnostics import McpDiagnostic
from mcp_gateway.mcps.handle import McpHandle, McpStatus
from mcp_gateway.mcps.lifecycle import McpLifecycle
from mcp_gateway.mcps.primitives import PrimitivesCapture
from mcp_gateway.mcps.runtime import ContainerConfig


class _Runtime:
    def __init__(self) -> None:
        self.preflighted: list[ContainerConfig] = []

    async def preflight(self, cfg: ContainerConfig) -> None:
        self.preflighted.append(cfg)
        return None

    async def inspect(self, name: str) -> None:
        return None


class _Subscriptions:
    def __init__(self) -> None:
        self.started: list[McpHandle] = []
        self.stopped: list[McpHandle] = []
        self.ended: list[McpHandle] = []
        self.started_gate = asyncio.Event()

    async def start_session(self, handle: McpHandle) -> None:
        self.started.append(handle)
        self.started_gate.set()

    def stop_session(self, handle: McpHandle) -> None:
        self.stopped.append(handle)

    async def end_session(self, handle: McpHandle) -> None:
        self.ended.append(handle)


class _Runner:
    def __init__(self) -> None:
        self.finalized_tools: list[tuple[McpHandle, list[Any], dict[str, dict[str, bool]]]] = []
        self.finalized_primitives: list[tuple[McpHandle, PrimitivesCapture]] = []
        self.scheduled: list[str] = []

    async def finalize_tools(
        self,
        handle: McpHandle,
        tools: list[Any],
        catalog_annotations: dict[str, dict[str, bool]],
    ) -> None:
        self.finalized_tools.append((handle, tools, catalog_annotations))

    def finalize_primitives(self, handle: McpHandle, capture: PrimitivesCapture) -> None:
        self.finalized_primitives.append((handle, capture))

    def schedule_tools_refresh(self, handle: McpHandle) -> None:
        self.scheduled.append("tools")

    def schedule_primitives_refresh(self, handle: McpHandle) -> None:
        self.scheduled.append("primitives")


class _Session:
    """Fake downstream session: the watchdog probe always loses the link."""

    protocol_version: str | None = None

    async def send_request(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("connection lost")


def _model() -> Mcp:
    return Mcp(
        id=1,
        workspace_id=1,
        workspace=Workspace(id=1, name="ws", slug="ws"),
        name="fake",
        catalog_key="absent-catalog-key",
        container_json={"image": "example/mcp"},
        env={},
        transport="stdio",
        persistent=False,
        data_path=None,
        enabled=True,
    )


def _handle(mcp: Mcp) -> McpHandle:
    return McpHandle(
        mcp=mcp,
        slug="fake",
        ws_slug="ws",
        container_name="mcp-gw-ws-fake",
        desired_key="desired",
    )


class _Connection:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.handlers: dict[str, Any] = {}

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self.result


class _Host:
    def __init__(self, *, session: Any = None, launch_error: Exception | None = None) -> None:
        self.runtime = _Runtime()
        self._subscriptions = _Subscriptions()
        self._connection_runner = _Runner()
        self._handles: dict[int, McpHandle] = {}
        self._lock = asyncio.Lock()
        self._session_factory: Any = None
        self._owned_ids: set[int] | None = None
        self.events: list[dict[str, Any]] = []
        self.tools_changed = 0
        self.resource_updates: list[tuple[McpHandle, str]] = []
        self.connection = _Connection(
            SimpleNamespace(
                session=session,
                era="legacy",
                protocol_version="2025-06-18",
                list_ttl_ms=None,
                list_cache_scope=None,
                tools=[SimpleNamespace(name="t")],
                primitives=PrimitivesCapture(server_capabilities=None),
                diagnostic=McpDiagnostic(
                    code="connect_ok", message="connected", phase="connect", status="ok"
                ),
                closed=asyncio.Event(),
            )
        )
        self.launch_error = launch_error

    def _names(self, mcp: Mcp) -> tuple[str, str, str, str]:
        return "ws", "fake", "mcp-gw-ws-fake", "mcp-gw-ws-fake-data"

    def _desired_key(self, mcp: Mcp) -> str:
        return "desired"

    async def _connect(self, handle: McpHandle) -> None: ...

    async def _disconnect(
        self,
        handle: McpHandle,
        status: McpStatus = McpStatus.STOPPED,
        drop_volume: bool = False,
    ) -> None: ...

    def _fire_tools_changed(self) -> None:
        self.tools_changed += 1

    def _fire_resource_updated(self, handle: McpHandle, original_uri: str) -> None:
        self.resource_updates.append((handle, original_uri))

    def _launch_config(
        self,
        mcp: Mcp,
        ws_slug: str = "",
        volume_name: str | None = None,
        *,
        include_persistent: bool = True,
    ) -> ContainerConfig:
        if self.launch_error is not None:
            raise self.launch_error
        return ContainerConfig(image="example/mcp")

    def _validate_transport(self, mcp: Mcp, cfg: ContainerConfig) -> None: ...

    def _create_connection(
        self,
        mcp: Mcp,
        cfg: ContainerConfig,
        name: str,
        ws_slug: str = "",
        *,
        tools_list_changed_handler: Any = None,
        resources_list_changed_handler: Any = None,
        prompts_list_changed_handler: Any = None,
        resource_updated_handler: Any = None,
    ) -> _Connection:
        self.connection.handlers = {
            "tools": tools_list_changed_handler,
            "resources": resources_list_changed_handler,
            "prompts": prompts_list_changed_handler,
            "updated": resource_updated_handler,
        }
        return self.connection

    def _catalog_entry(self, mcp: Mcp) -> Any:
        return SimpleNamespace(tool_annotations={"t": {"readOnlyHint": True}})

    async def _record_event(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


async def test_run_connection_finalizes_subscribes_and_stops_deliberately() -> None:
    host = _Host(session=_Session())
    handle = _handle(_model())
    lifecycle = McpLifecycle(host)  # type: ignore[arg-type]

    task = asyncio.create_task(lifecycle.run_connection(handle))
    await asyncio.wait_for(host._subscriptions.started_gate.wait(), timeout=5)

    assert handle.status == McpStatus.CONNECTED
    assert host._connection_runner.finalized_tools[0][1] == [SimpleNamespace(name="t")]
    assert host._connection_runner.finalized_tools[0][2] == {"t": {"readOnlyHint": True}}
    assert len(host._connection_runner.finalized_primitives) == 1
    assert [e["operation"] for e in host.events] == ["connect"]
    assert host.events[0]["diagnostic"].code == "connect_ok"

    handle._stop.set()
    await asyncio.wait_for(task, timeout=5)

    assert handle.status == McpStatus.STOPPED
    assert host._subscriptions.stopped == [handle]
    assert host._subscriptions.ended == [handle]
    assert host.tools_changed >= 1


async def test_run_connection_records_an_unexpected_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_heartbeat_interval_seconds", 0.01)
    host = _Host(session=_Session())
    handle = _handle(_model())
    lifecycle = McpLifecycle(host)  # type: ignore[arg-type]

    await asyncio.wait_for(lifecycle.run_connection(handle), timeout=5)

    assert handle.status == McpStatus.FAILED
    assert handle.reconnect_at is not None
    assert handle.diagnostic_code == "disconnected"
    assert [e["operation"] for e in host.events] == ["connect", "connect"]
    assert host.events[-1]["retry_at"] == handle.reconnect_at
    assert host._subscriptions.ended == [handle]


async def test_run_connection_reconnects_when_read_stream_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dead downstream is detected from stream closure, not the watchdog.

    With the heartbeat watchdog disabled (interval 0), the SDK dispatcher
    just stops on EOF: the manager must treat the transport read-stream
    closure as a lost connection, clear the session and schedule a retry.
    """
    monkeypatch.setattr(settings, "mcp_heartbeat_interval_seconds", 0)
    host = _Host(session=_Session())
    handle = _handle(_model())
    lifecycle = McpLifecycle(host)  # type: ignore[arg-type]

    task = asyncio.create_task(lifecycle.run_connection(handle))
    await asyncio.wait_for(host._subscriptions.started_gate.wait(), timeout=5)
    assert handle.status == McpStatus.CONNECTED

    host.connection.result.closed.set()
    await asyncio.wait_for(task, timeout=5)

    assert handle.status == McpStatus.FAILED
    assert handle.session is None
    assert handle.reconnect_at is not None
    assert handle.diagnostic_code == "disconnected"
    assert host.events[-1]["retry_at"] == handle.reconnect_at
    assert host._subscriptions.ended == [handle]


async def test_cancel_connection_propagates_non_noise_exception_group() -> None:
    """Only cancellation/transport groups are swallowed during teardown."""
    host = _Host(session=_Session())
    handle = _handle(_model())
    lifecycle = McpLifecycle(host)  # type: ignore[arg-type]

    async def fatal() -> None:
        raise BaseExceptionGroup("fatal teardown", [SystemExit(1)])

    handle._task = asyncio.create_task(fatal())
    await asyncio.wait({handle._task})

    with pytest.raises(BaseExceptionGroup):
        await lifecycle.cancel_connection(handle)

    assert handle._task is None


async def test_run_connection_records_launch_config_failure() -> None:
    host = _Host(launch_error=RuntimeError("bad spec"))
    handle = _handle(_model())
    lifecycle = McpLifecycle(host)  # type: ignore[arg-type]

    await lifecycle.run_connection(handle)

    assert handle.status == McpStatus.FAILED
    assert handle.diagnostic_code == "invalid_container_config"
    assert host.events[-1]["diagnostic"].phase == "preflight"
    # No session was ever opened, so there is no listen driver to end.
    assert host._subscriptions.ended == []
