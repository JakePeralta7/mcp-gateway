"""Revisioned-snapshot reload races: notifier coalescing + handler re-verification.

These are service-free unit tests. The store-level race (a concurrent commit
landing between a reload's row read and its revision read) needs a real
database and lives in the e2e catalog suites; here the handler loop and the
notifier dispatch coalescing are exercised with stubs.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import pytest

from app.config_notifier import ResourceNotifier
from app.config_store import ConfigError, reload_on_notification
from app.db.revisioned import CATALOG_RESOURCE, load_revisioned_snapshot
from app.mcps.catalog_store import reload_on_catalog_notification
from app.proxy.approval_notifier import CHANNEL as APPROVAL_CHANNEL
from app.proxy.approval_notifier import ApprovalNotifier
from app.proxy.rbac import (
    GRANT_INVALIDATION_CHANNEL,
    Grant,
    GrantCache,
    GrantCacheNotifier,
)
from app.skills.catalog_store import reload_on_skill_catalog_notification


async def test_notifier_coalesces_revisions_while_callback_in_flight() -> None:
    """Dispatch coalesces revisions under an in-flight callback; fails if a revision is dropped."""
    notifier = ResourceNotifier("test-channel", "test", "SELECT 1")
    # start() would wire the loop from a real engine; dispatch only needs it set.
    notifier._loop = asyncio.get_running_loop()
    calls: list[int] = []
    entered = asyncio.Event()
    release = asyncio.Event()
    saw_3 = asyncio.Event()
    saw_4 = asyncio.Event()
    active = 0
    max_active = 0

    async def callback(revision: int) -> None:
        nonlocal active, max_active
        calls.append(revision)
        active += 1
        max_active = max(max_active, active)
        if revision == 1:
            entered.set()
        elif revision == 3:
            saw_3.set()
        elif revision == 4:
            saw_4.set()
        try:
            if revision == 1:
                await release.wait()
        finally:
            active -= 1

    notifier.subscribe(callback)
    notifier._dispatch_revision(1)
    await asyncio.wait_for(entered.wait(), timeout=5)
    # While the first dispatch is blocked, further revisions must fold into a
    # single pending follow-up carrying the latest revision.
    notifier._dispatch_revision(2)
    notifier._dispatch_revision(3)
    notifier._dispatch_revision(2)
    release.set()
    await asyncio.wait_for(saw_3.wait(), timeout=5)
    assert calls == [1, 3]
    assert max_active == 1

    # Once idle, the next revision dispatches immediately again.
    notifier._dispatch_revision(4)
    await asyncio.wait_for(saw_4.wait(), timeout=5)
    assert calls == [1, 3, 4]
    assert max_active == 1


class _StubStore:
    """Minimal stand-in for a revisioned store: reloads walk a revision script."""

    def __init__(self, reload_revisions: list[int], *, revision: int = 0) -> None:
        self._revision = revision
        self._reload_revisions = list(reload_revisions)
        self.reload_calls = 0

    @property
    def revision(self) -> int:
        return self._revision

    async def reload(self) -> None:
        self.reload_calls += 1
        if self._reload_revisions:
            self._revision = self._reload_revisions.pop(0)


async def test_catalog_notification_handler_reloads_until_revision_visible() -> None:
    store = _StubStore([1, 2])
    await reload_on_catalog_notification(store, 2)  # type: ignore[arg-type]
    assert store.reload_calls == 2
    assert store.revision == 2


async def test_catalog_notification_handler_skips_seen_revision() -> None:
    store = _StubStore([], revision=5)
    await reload_on_catalog_notification(store, 3)  # type: ignore[arg-type]
    assert store.reload_calls == 0


async def test_skill_notification_handler_reloads_until_revision_visible() -> None:
    store = _StubStore([1, 2])
    await reload_on_skill_catalog_notification(store, 2)  # type: ignore[arg-type]
    assert store.reload_calls == 2
    assert store.revision == 2


async def test_skill_notification_handler_skips_seen_revision() -> None:
    store = _StubStore([], revision=5)
    await reload_on_skill_catalog_notification(store, 3)  # type: ignore[arg-type]
    assert store.reload_calls == 0


class _FakeDriver:
    def __init__(self) -> None:
        self.listeners: list[tuple[str, object]] = []

    async def add_listener(self, channel: str, callback: object) -> None:
        self.listeners.append((channel, callback))

    async def remove_listener(self, channel: str, callback: object) -> None:
        self.listeners.remove((channel, callback))


class _FakeRawConnection:
    def __init__(self, driver: _FakeDriver) -> None:
        self.driver_connection = driver


class _FakeConnection:
    def __init__(self, driver: _FakeDriver) -> None:
        self._raw = _FakeRawConnection(driver)
        self.closed = False

    async def get_raw_connection(self) -> _FakeRawConnection:
        return self._raw

    async def execute(self, statement: object) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


class _FakeEngine:
    def __init__(self) -> None:
        self.driver = _FakeDriver()
        self.connections: list[_FakeConnection] = []

    async def connect(self) -> _FakeConnection:
        connection = _FakeConnection(self.driver)
        self.connections.append(connection)
        return connection


async def _seed_grant(cache: GrantCache, agent_id: int) -> None:
    grant = Grant(
        agent_id=agent_id,
        agent_name=f"agent-{agent_id}",
        allowed=frozenset({(1, "echo")}),
    )
    await cache.put(agent_id, grant, ttl_seconds=300.0)


def test_grant_notifier_poll_interval_is_bounded_by_ttl() -> None:
    assert GrantCacheNotifier._poll_interval_for_ttl(30.0) == 30.0
    assert GrantCacheNotifier._poll_interval_for_ttl(120.0) == 30.0
    assert GrantCacheNotifier._poll_interval_for_ttl(10.0) == 10.0
    assert GrantCacheNotifier._poll_interval_for_ttl(0.0) == 30.0


async def test_grant_notifier_poll_clears_cache_without_notify() -> None:
    cache = GrantCache()
    await _seed_grant(cache, 1)
    await _seed_grant(cache, 2)
    notifier = GrantCacheNotifier(cache)
    await notifier._poll_once()
    assert len(cache) == 0


async def test_grant_notifier_poll_loop_fires_repeatedly() -> None:
    cache = GrantCache()
    await _seed_grant(cache, 1)
    notifier = GrantCacheNotifier(cache, poll_interval=0.0)
    calls = 0
    original_poll_once = notifier._poll_once

    async def counting_poll_once() -> None:
        nonlocal calls
        calls += 1
        await original_poll_once()
        if calls >= 3:
            notifier._stopping = True

    notifier._poll_once = counting_poll_once  # type: ignore[method-assign]
    notifier._stopping = False
    await notifier._poll_loop()  # sleep(0) yields only; no real-time waiting
    assert calls == 3
    assert len(cache) == 0


async def test_grant_notifier_reconnect_reinspect_clears_cache() -> None:
    cache = GrantCache()
    await _seed_grant(cache, 7)
    notifier = GrantCacheNotifier(cache)
    engine = _FakeEngine()
    notifier._engine = engine
    await notifier._open_listener()
    assert len(cache) == 0
    assert engine.driver.listeners == [(GRANT_INVALIDATION_CHANNEL, notifier._on_notification)]


async def test_approval_notifier_reconnect_wakes_waiters() -> None:
    notifier = ApprovalNotifier()
    event = notifier.subscribe(42)
    engine = _FakeEngine()
    notifier._engine = engine
    await notifier._open_listener()
    assert event.is_set()
    assert engine.driver.listeners == [(APPROVAL_CHANNEL, notifier._on_notification)]
    notifier.unsubscribe(42, event)
    assert notifier.subscriber_count() == 0


class _ScriptedResult:
    def __init__(self, value: int) -> None:
        self._value = value

    def scalar_one_or_none(self) -> int:
        return self._value


class _ScriptedDb:
    def __init__(self, revisions: list[int]) -> None:
        self._revisions = iter(revisions)

    async def execute(self, statement: object) -> _ScriptedResult:
        return _ScriptedResult(next(self._revisions))


def _scripted_factory(revisions: list[int]):  # noqa: ANN202
    db = _ScriptedDb(revisions)

    @asynccontextmanager
    async def factory():  # noqa: ANN202
        yield db

    return factory


async def test_snapshot_helper_retries_until_revision_stable() -> None:
    calls = 0

    async def load_rows(db: object) -> int:
        nonlocal calls
        calls += 1
        return calls

    result, revision = await load_revisioned_snapshot(
        _scripted_factory([1, 2, 2, 2]),  # type: ignore[arg-type]
        CATALOG_RESOURCE,
        load_rows,  # type: ignore[arg-type]
        changed_error=lambda: RuntimeError("changed repeatedly"),
        label="test",
        log=logging.getLogger(__name__),
    )
    assert (result, revision, calls) == (2, 2, 2)


async def test_snapshot_helper_raises_after_exhausting_attempts() -> None:
    calls = 0

    async def load_rows(db: object) -> int:
        nonlocal calls
        calls += 1
        return calls

    with pytest.raises(RuntimeError, match="changed repeatedly"):
        await load_revisioned_snapshot(
            _scripted_factory([1, 2, 2, 3, 3, 4]),  # type: ignore[arg-type]
            CATALOG_RESOURCE,
            load_rows,  # type: ignore[arg-type]
            changed_error=lambda: RuntimeError("changed repeatedly"),
            label="test",
            log=logging.getLogger(__name__),
        )
    assert calls == 3


async def test_config_notification_handler_reloads_until_revision_visible() -> None:
    store = _StubStore([1, 2])
    await reload_on_notification(store, 2)  # type: ignore[arg-type]
    assert store.reload_calls == 2
    assert store.revision == 2


async def test_config_notification_handler_swallows_config_error() -> None:
    class _RaisingStore(_StubStore):
        async def reload(self) -> None:
            self.reload_calls += 1
            raise ConfigError("invalid stored config")

    store = _RaisingStore([])
    await reload_on_notification(store, 9)  # type: ignore[arg-type]
    assert store.reload_calls == 1
