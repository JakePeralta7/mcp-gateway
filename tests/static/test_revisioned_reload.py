"""Revisioned-snapshot reload races: notifier coalescing + handler re-verification.

These are service-free unit tests. The store-level race (a concurrent commit
landing between a reload's row read and its revision read) needs a real
database and lives in the e2e catalog suites; here the handler loop and the
notifier dispatch coalescing are exercised with stubs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from mcp_gateway.config_notifier import ResourceNotifier
from mcp_gateway.mcps.catalog_store import reload_on_catalog_notification
from mcp_gateway.skills.catalog_store import reload_on_skill_catalog_notification


async def _wait_for(predicate: Callable[[], bool]) -> None:
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met in time")


async def test_notifier_coalesces_revisions_while_callback_in_flight() -> None:
    notifier = ResourceNotifier("test-channel", "test", "SELECT 1")
    # start() would wire the loop from a real engine; dispatch only needs it set.
    notifier._loop = asyncio.get_running_loop()
    calls: list[int] = []
    entered = asyncio.Event()
    release = asyncio.Event()
    active = 0
    max_active = 0

    async def callback(revision: int) -> None:
        nonlocal active, max_active
        calls.append(revision)
        active += 1
        max_active = max(max_active, active)
        entered.set()
        try:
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
    await _wait_for(lambda: calls == [1, 3])
    assert max_active == 1

    # Once idle, the next revision dispatches immediately again.
    notifier._dispatch_revision(4)
    await _wait_for(lambda: calls == [1, 3, 4])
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
