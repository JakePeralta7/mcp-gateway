"""ListenConnection lifecycle and notifier post-open hooks (service-free).

The LISTEN connection/health/backoff lifecycle used to be copied into three
notifiers. These tests pin the extracted helper on its own (fake engine/driver
doubles, injected sleep) and pin the notifier hooks it must keep calling.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from mcp_gateway.config_notifier import ResourceNotifier
from mcp_gateway.listen import ListenConnection
from mcp_gateway.proxy.approval_notifier import ApprovalNotifier
from mcp_gateway.proxy.rbac import GrantCache, GrantCacheNotifier


class _FakeDriver:
    def __init__(self) -> None:
        self.listeners: list[tuple[str, object]] = []
        self.fail_add = False

    async def add_listener(self, channel: str, callback: object) -> None:
        if self.fail_add:
            raise RuntimeError("add_listener failed")
        self.listeners.append((channel, callback))

    async def remove_listener(self, channel: str, callback: object) -> None:
        self.listeners.remove((channel, callback))


class _FakeRawConnection:
    def __init__(self, driver: _FakeDriver) -> None:
        self.driver_connection = driver


class _FakeConnection:
    def __init__(self, engine: _FakeEngine) -> None:
        self._engine = engine
        self._raw = _FakeRawConnection(engine.driver)
        self.closed = 0
        self.rollbacks = 0

    async def get_raw_connection(self) -> _FakeRawConnection:
        return self._raw

    async def execute(self, statement: object) -> None:
        if self._engine.ping_failures:
            self._engine.ping_failures -= 1
            raise RuntimeError("health ping failed")

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def close(self) -> None:
        self.closed += 1


class _FakeEngine:
    def __init__(self) -> None:
        self.driver = _FakeDriver()
        self.connections: list[_FakeConnection] = []
        self.disposed = False
        self.connect_error: Exception | None = None
        self.ping_failures = 0

    async def connect(self) -> _FakeConnection:
        if self.connect_error is not None:
            raise self.connect_error
        connection = _FakeConnection(self)
        self.connections.append(connection)
        return connection

    async def dispose(self) -> None:
        self.disposed = True


def _noop_notification(*_args: Any) -> None:
    return None


def _healthy_recorder(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        "mcp_gateway.listen.set_notifier_healthy",
        lambda channel, healthy: calls.append((channel, healthy)),
    )
    return calls


async def test_open_registers_listener_and_reports_healthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    healthy = _healthy_recorder(monkeypatch)
    engine = _FakeEngine()
    listen = ListenConnection(channel="chan", label="test", on_notification=_noop_notification)
    listen.engine = engine

    await listen.open()

    assert engine.driver.listeners == [("chan", _noop_notification)]
    assert listen.connection is engine.connections[0]
    assert listen.raw_driver is engine.driver
    assert healthy == [("chan", True)]


async def test_open_failure_closes_half_open_connection_and_never_reports_healthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    healthy = _healthy_recorder(monkeypatch)
    engine = _FakeEngine()
    engine.driver.fail_add = True
    listen = ListenConnection(channel="chan", label="test", on_notification=_noop_notification)
    listen.engine = engine

    with pytest.raises(RuntimeError, match="add_listener failed"):
        await listen.open()

    assert engine.connections[0].closed == 1
    assert listen.connection is None
    assert listen.raw_driver is None
    assert ("chan", True) not in healthy


async def test_open_without_engine_raises() -> None:
    listen = ListenConnection(channel="chan", label="test", on_notification=_noop_notification)
    with pytest.raises(RuntimeError, match="listener engine is not configured"):
        await listen.open()


async def test_close_is_idempotent() -> None:
    engine = _FakeEngine()
    listen = ListenConnection(channel="chan", label="test", on_notification=_noop_notification)
    listen.engine = engine
    await listen.open()
    connection = listen.connection

    await listen.close()
    await listen.close()

    assert connection.closed == 1
    assert listen.connection is None
    assert listen.raw_driver is None


async def test_run_reconnects_after_health_failure_and_resets_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _healthy_recorder(monkeypatch)
    reconnects: list[str] = []
    monkeypatch.setattr("mcp_gateway.listen.record_notifier_reconnect", reconnects.append)
    engine = _FakeEngine()
    engine.ping_failures = 1
    sleeps: list[float] = []
    opened: list[int] = []

    async def on_open() -> None:
        opened.append(1)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        # Once the reconnect's health sleep starts, ask run() to finish.
        if len(engine.connections) >= 2 and engine.connections[-1] is listen.connection:
            listen.stopping = True

    listen = ListenConnection(
        channel="chan",
        label="test",
        on_notification=_noop_notification,
        health_interval=0.01,
        backoff_initial=0.5,
        backoff_max=2.0,
        sleep=sleep,
        on_open=on_open,
    )
    listen.engine = engine

    await asyncio.wait_for(listen.run(), timeout=5)

    assert sleeps == [0.01, 0.5, 0.01]
    assert len(engine.connections) == 2
    assert engine.connections[0].closed == 1
    assert engine.driver.listeners[-1] == ("chan", _noop_notification)
    assert reconnects == ["chan"]
    assert opened == [1, 1]


async def test_health_check_ends_the_probe_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every SELECT 1 probe is followed by a rollback.

    The long-lived LISTEN connection must not sit "idle in transaction":
    the probe autobegins a transaction, and leaving it open pins a snapshot
    and blocks vacuum on every replica.
    """
    _healthy_recorder(monkeypatch)
    engine = _FakeEngine()
    probes = 0

    async def sleep(_delay: float) -> None:
        nonlocal probes
        probes += 1
        if probes == 3:
            listen.stopping = True

    listen = ListenConnection(
        channel="chan",
        label="test",
        on_notification=_noop_notification,
        health_interval=0.01,
        sleep=sleep,
    )
    listen.engine = engine

    await asyncio.wait_for(listen.run(), timeout=5)

    assert engine.connections[0].rollbacks == 3


async def test_backoff_doubles_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    _healthy_recorder(monkeypatch)
    monkeypatch.setattr("mcp_gateway.listen.record_notifier_reconnect", lambda _ch: None)
    engine = _FakeEngine()
    engine.connect_error = RuntimeError("no connection")
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 5:
            listen.stopping = True

    listen = ListenConnection(
        channel="chan",
        label="test",
        on_notification=_noop_notification,
        backoff_initial=1.0,
        backoff_max=4.0,
        sleep=sleep,
    )
    listen.engine = engine

    await asyncio.wait_for(listen.run(), timeout=5)

    assert delays == [1.0, 2.0, 4.0, 4.0, 4.0]


async def test_stop_cancels_task_removes_listener_closes_and_disposes_owned_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _healthy_recorder(monkeypatch)
    source = _FakeEngine()
    owned = _FakeEngine()
    listen = ListenConnection(
        channel="chan",
        label="test",
        on_notification=_noop_notification,
        engine_factory=lambda _engine: owned,
    )

    await listen.start(source, open_first=True)
    await asyncio.sleep(0)  # let the run task start before cancelling it

    connection = listen.connection
    task = listen._task
    assert listen.engine is owned
    assert owned.driver.listeners == [("chan", _noop_notification)]
    assert connection is not None
    assert task is not None

    await listen.stop()

    assert task.done()
    assert owned.driver.listeners == []
    assert connection.closed == 1
    assert owned.disposed is True
    assert listen.engine is None
    # Idempotent: a second stop is a no-op.
    await listen.stop()


async def test_stop_keeps_unowned_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    _healthy_recorder(monkeypatch)
    source = _FakeEngine()
    listen = ListenConnection(
        channel="chan",
        label="test",
        on_notification=_noop_notification,
        engine_factory=lambda _engine: None,
    )

    await listen.start(source, open_first=True)
    await asyncio.sleep(0)  # let the run task start before cancelling it
    await listen.stop()

    assert listen.engine is source
    assert source.disposed is False


async def test_resource_notifier_open_listener_polls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    polled: list[ResourceNotifier] = []

    async def recorder(self: ResourceNotifier) -> None:
        polled.append(self)

    # Constructed after the patch, so the helper's on_open hook binds to it.
    monkeypatch.setattr(ResourceNotifier, "_poll_once", recorder)
    notifier = ResourceNotifier("chan", "test", "SELECT 1")
    engine = _FakeEngine()
    notifier._engine = engine

    await notifier._open_listener()

    assert polled == [notifier]
    assert engine.driver.listeners == [("chan", notifier._on_notification)]


@pytest.mark.parametrize(
    "factory",
    [
        lambda: ResourceNotifier("chan", "test", "SELECT 1"),
        lambda: ApprovalNotifier(),
        lambda: GrantCacheNotifier(GrantCache()),
    ],
)
def test_notifier_compatibility_properties_forward_to_listen(
    factory: Any,
) -> None:
    notifier = factory()
    engine = object()

    notifier._engine = engine
    notifier._stopping = True

    assert notifier._listen.engine is engine
    assert notifier._connection is notifier._listen.connection
    assert notifier._listen.stopping is True
