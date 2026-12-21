"""Characterization tests for the extracted DownstreamSubscriptions collaborator.

The subscription intent set, the modern listen driver (generations, filter
rebuilds) and the reconnect restore moved out of McpManager; these tests pin
the behavior the manager used to implement inline. No DB, network or Docker:
fake sessions and a queue-backed fake listen factory only.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import types
from mcp.client.subscriptions import ListenNotSupportedError, SubscriptionLost
from mcp.shared.subscriptions import (
    PromptsListChanged,
    ResourcesListChanged,
    ResourceUpdated,
)

from mcp_gateway.mcps.subscriptions import DownstreamSubscriptions


def _caps(*, resources: bool = True, prompts: bool = True) -> types.ServerCapabilities:
    return types.ServerCapabilities(
        resources=(
            types.ResourcesCapability(list_changed=True, subscribe=True) if resources else None
        ),
        prompts=types.PromptsCapability(list_changed=True) if prompts else None,
    )


class _Session:
    """Fake downstream ClientSession slice (legacy subscribe/unsubscribe)."""

    def __init__(self) -> None:
        self.subscribes: list[str] = []
        self.unsubscribes: list[str] = []
        self.fail_subscribe = False
        self.fail_unsubscribe = False
        self.fail_uris: set[str] = set()

    async def subscribe_resource(self, uri: str, **_kwargs: Any) -> types.EmptyResult:
        self.subscribes.append(uri)
        if self.fail_subscribe or uri in self.fail_uris:
            raise RuntimeError("downstream refused")
        return types.EmptyResult()

    async def unsubscribe_resource(self, uri: str, **_kwargs: Any) -> types.EmptyResult:
        self.unsubscribes.append(uri)
        if self.fail_unsubscribe:
            raise RuntimeError("downstream refused")
        return types.EmptyResult()


def _handle(
    mcp_id: int = 1,
    *,
    session: Any = None,
    era: str = "legacy",
    caps: types.ServerCapabilities | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        mcp=SimpleNamespace(id=mcp_id, name="alpha"),
        session=session,
        era=era,
        server_capabilities=caps,
        connected=True,
    )


class _FakeSubscription:
    def __init__(self, queue: asyncio.Queue[Any]) -> None:
        self._queue = queue

    def __aiter__(self) -> _FakeSubscription:
        return self

    async def __anext__(self) -> Any:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


class _SlowCancelSubscription(_FakeSubscription):
    """Yields once while handling cancellation, so a restarter that does not
    await the old task's exit enters the next stream while it is still live."""

    async def __anext__(self) -> Any:
        try:
            return await super().__anext__()
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            raise


class _RaisingSubscription:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def __aiter__(self) -> _RaisingSubscription:
        return self

    async def __anext__(self) -> Any:
        raise self._exc


class _StickySubscription:
    """Delivers one queued event even after the driver task is cancelled.

    Models the race where an event is already in flight when the generation
    is invalidated: the cancellation is suppressed once so the stale event
    still reaches the driver body.
    """

    def __init__(self, queue: asyncio.Queue[Any]) -> None:
        self._queue = queue
        self.suppressed = 0

    def __aiter__(self) -> _StickySubscription:
        return self

    async def __anext__(self) -> Any:
        try:
            item = await self._queue.get()
        except asyncio.CancelledError:
            self.suppressed += 1
            if self._queue.empty():
                raise
            item = self._queue.get_nowait()
        if item is None:
            raise StopAsyncIteration
        return item


def _recording_listen(filters: list[tuple[bool, bool, tuple[str, ...]]], queue: asyncio.Queue[Any]):
    @asynccontextmanager
    async def _listen(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any = (),
    ) -> Any:
        filters.append(
            (resources_list_changed, prompts_list_changed, tuple(resource_subscriptions))
        )
        yield _FakeSubscription(queue)

    return _listen


async def _settle(rounds: int = 20) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


def _subs(
    *,
    listen_factory: Any = None,
    refreshed: list[int] | None = None,
    updated: list[tuple[Any, str]] | None = None,
) -> DownstreamSubscriptions:
    if refreshed is None:
        refreshed = []
    if updated is None:
        updated = []
    kwargs: dict[str, Any] = {
        "schedule_primitives_refresh": lambda handle: refreshed.append(handle.mcp.id),
        "fire_resource_updated": lambda handle, uri: updated.append((handle, uri)),
        "reconnect_delay_seconds": 0.0,
    }
    if listen_factory is not None:
        kwargs["listen_factory"] = listen_factory
    return DownstreamSubscriptions(**kwargs)


async def test_subscribe_legacy_records_desired_and_subscribes() -> None:
    session = _Session()
    subs = _subs()
    handle = _handle(session=session, era="legacy")
    await subs.subscribe(handle, "file:///a.txt")
    assert subs.desired(1) == {"file:///a.txt"}
    assert session.subscribes == ["file:///a.txt"]


async def test_subscribe_failure_rolls_back_desired() -> None:
    session = _Session()
    session.fail_subscribe = True
    subs = _subs()
    handle = _handle(session=session, era="legacy")
    with pytest.raises(RuntimeError):
        await subs.subscribe(handle, "file:///a.txt")
    assert subs.desired(1) == set()


async def test_subscribe_modern_starts_listen_without_legacy_subscribe() -> None:
    session = _Session()
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    subs = _subs(listen_factory=_recording_listen(filters, asyncio.Queue()))
    handle = _handle(session=session, era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    assert filters == [(True, True, ("file:///a.txt",))]
    assert session.subscribes == []
    await subs.stop_and_join_listen(handle)


async def test_unsubscribe_legacy_releases_and_swallows_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = _Session()
    subs = _subs()
    handle = _handle(session=session, era="legacy")
    await subs.subscribe(handle, "file:///a.txt")
    await subs.unsubscribe(handle, "file:///a.txt")
    assert session.unsubscribes == ["file:///a.txt"]
    assert subs.desired(1) == set()

    await subs.subscribe(handle, "file:///a.txt")
    session.fail_unsubscribe = True
    with caplog.at_level(logging.WARNING):
        await subs.unsubscribe(handle, "file:///a.txt")
    assert session.unsubscribes == ["file:///a.txt", "file:///a.txt"]
    assert "downstream resource unsubscribe failed" in caplog.text
    assert subs.desired(1) == set()


async def test_unsubscribe_modern_restarts_listen_filter() -> None:
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    subs = _subs(listen_factory=_recording_listen(filters, asyncio.Queue()))
    handle = _handle(session=object(), era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await subs.subscribe(handle, "file:///b.txt")
    await _settle()
    await subs.unsubscribe(handle, "file:///a.txt")
    await _settle()
    assert filters[-1] == (True, True, ("file:///b.txt",))
    await subs.stop_and_join_listen(handle)


async def test_restore_legacy_replays_sorted_desired_best_effort() -> None:
    session = _Session()
    subs = _subs()
    handle = _handle(session=session, era="legacy")
    await subs.subscribe(handle, "file:///b.txt")
    await subs.subscribe(handle, "file:///a.txt")
    session.subscribes.clear()
    session.fail_uris.add("file:///b.txt")
    await subs.restore(handle)
    assert session.subscribes == ["file:///a.txt", "file:///b.txt"]


async def test_restore_modern_is_a_noop() -> None:
    session = _Session()
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    subs = _subs(listen_factory=_recording_listen(filters, asyncio.Queue()))
    handle = _handle(session=session, era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    filters.clear()
    await subs.restore(handle)
    assert session.subscribes == []
    assert filters == []
    await subs.stop_and_join_listen(handle)


@pytest.mark.parametrize(
    ("era", "session", "caps"),
    [
        ("legacy", object(), _caps()),
        ("modern", None, _caps()),
        ("modern", object(), None),
        ("modern", object(), types.ServerCapabilities()),
    ],
    ids=["legacy-era", "no-session", "no-capabilities", "no-resource-or-prompt-caps"],
)
async def test_start_listen_noop_matrix(
    era: str,
    session: Any,
    caps: types.ServerCapabilities | None,
) -> None:
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    subs = _subs(listen_factory=_recording_listen(filters, asyncio.Queue()))
    handle = _handle(session=session, era=era, caps=caps)
    await subs.start_listen(handle)
    assert subs.listen_task(1) is None
    assert filters == []


async def test_start_listen_restart_awaits_old_task() -> None:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    entered: list[tuple[tuple[str, ...], bool | None]] = []
    holder: dict[str, Any] = {}

    @asynccontextmanager
    async def _listen(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any = (),
    ) -> Any:
        previous = holder.get("task")
        entered.append(
            (tuple(resource_subscriptions), previous.done() if previous is not None else None)
        )
        yield _SlowCancelSubscription(queue)

    subs = _subs(listen_factory=_listen)
    handle = _handle(session=object(), era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    first = subs.listen_task(1)
    assert first is not None
    holder["task"] = first
    await subs.subscribe(handle, "file:///b.txt")
    await _settle()
    assert first.done()
    assert entered == [
        (("file:///a.txt",), None),
        (("file:///a.txt", "file:///b.txt"), True),
    ]
    await subs.stop_and_join_listen(handle)
    assert subs.listen_task(1) is None


async def test_stop_listen_invalidates_generation_and_reaps_after_join() -> None:
    subs = _subs(listen_factory=_recording_listen([], asyncio.Queue()))
    handle = _handle(session=object(), era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    task = subs.listen_task(1)
    assert task is not None
    generation = subs.listen_generation(1)
    assert subs.stop_listen(handle) is task
    assert subs.listen_generation(1) == generation + 1
    await subs.stop_and_join_listen(handle)
    assert subs.listen_task(1) is None
    assert subs.stop_listen(handle) is None
    await subs.stop_and_join_listen(handle)


async def test_run_listen_events_and_desired_filter() -> None:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    refreshed: list[int] = []
    updated: list[tuple[Any, str]] = []
    subs = _subs(
        listen_factory=_recording_listen(filters, queue),
        refreshed=refreshed,
        updated=updated,
    )
    handle = _handle(session=object(), era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    await queue.put(ResourceUpdated(uri="file:///a.txt"))
    await queue.put(ResourceUpdated(uri="file:///other.txt"))
    await queue.put(ResourcesListChanged())
    await queue.put(PromptsListChanged())
    await _settle()
    assert updated == [(handle, "file:///a.txt")]
    assert refreshed == [1, 1]
    await subs.stop_and_join_listen(handle)


async def test_run_listen_subscription_lost_relists() -> None:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    entries: list[int] = []
    refreshed: list[int] = []

    @asynccontextmanager
    async def _listen(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any = (),
    ) -> Any:
        entries.append(1)
        if len(entries) == 1:
            yield _RaisingSubscription(SubscriptionLost())
        else:
            yield _FakeSubscription(queue)

    subs = _subs(listen_factory=_listen, refreshed=refreshed)
    handle = _handle(session=object(), era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    assert len(entries) == 2
    assert refreshed == [1]
    await subs.stop_and_join_listen(handle)


async def test_run_listen_unsupported_and_error_degrade() -> None:
    entries: list[str] = []
    refreshed: list[int] = []

    @asynccontextmanager
    async def _unsupported(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any = (),
    ) -> Any:
        entries.append("unsupported")
        raise ListenNotSupportedError(None)
        yield  # pragma: no cover - unreachable, keeps this a generator

    @asynccontextmanager
    async def _broken(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any = (),
    ) -> Any:
        entries.append("broken")
        yield _RaisingSubscription(RuntimeError("stream exploded"))

    for factory in (_unsupported, _broken):
        subs = _subs(listen_factory=factory, refreshed=refreshed)
        handle = _handle(session=object(), era="modern", caps=_caps())
        await subs.subscribe(handle, "file:///a.txt")
        await _settle()
        await subs.stop_and_join_listen(handle)
    assert entries == ["unsupported", "broken"]
    assert refreshed == []


async def test_run_listen_stale_generation_stops() -> None:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    refreshed: list[int] = []
    updated: list[tuple[Any, str]] = []
    subs = _subs(
        listen_factory=lambda *a, **k: _sticky_listen(filters, queue),
        refreshed=refreshed,
        updated=updated,
    )
    handle = _handle(session=object(), era="modern", caps=_caps())
    await subs.subscribe(handle, "file:///a.txt")
    await _settle()
    await queue.put(ResourcesListChanged())
    await queue.put(ResourceUpdated(uri="file:///a.txt"))
    subs.stop_listen(handle)
    await _settle()
    assert refreshed == []
    assert updated == []
    await subs.stop_and_join_listen(handle)


@asynccontextmanager
async def _sticky_listen(
    filters: list[tuple[bool, bool, tuple[str, ...]]],
    queue: asyncio.Queue[Any],
):
    yield _StickySubscription(queue)


async def test_start_session_legacy_restores_without_listening() -> None:
    session = _Session()
    subs = _subs()
    handle = _handle(session=session, era="legacy")
    await subs.subscribe(handle, "file:///a.txt")
    session.subscribes.clear()

    await subs.start_session(handle)

    assert session.subscribes == ["file:///a.txt"]
    assert subs.listen_task(1) is None


async def test_start_session_modern_starts_listen_and_end_session_joins() -> None:
    filters: list[tuple[bool, bool, tuple[str, ...]]] = []
    subs = _subs(listen_factory=_recording_listen(filters, asyncio.Queue()))
    handle = _handle(session=object(), era="modern", caps=_caps())

    await subs.start_session(handle)
    await _settle()

    task = subs.listen_task(1)
    assert task is not None
    assert filters == [(True, True, ())]

    await subs.end_session(handle)

    assert task.done()
    assert subs.listen_task(1) is None


# -- rapid stream churn backoff ---------------------------------------------


def test_reconnect_delay_doubles_and_caps() -> None:
    subs = DownstreamSubscriptions(
        schedule_primitives_refresh=lambda handle: None,
        fire_resource_updated=lambda handle, uri: None,
        reconnect_delay_seconds=1.0,
        max_reconnect_delay_seconds=8.0,
    )
    # 0 = no short stream yet; every further short stream doubles the delay.
    assert [subs._reconnect_delay(n) for n in range(6)] == [1.0, 1.0, 2.0, 4.0, 8.0, 8.0]


async def test_run_listen_backs_off_after_rapid_stream_ends() -> None:
    """A downstream cycling its listen stream settles instead of re-opening 1/s."""
    delays: list[float] = []
    entries: list[int] = []
    refreshed: list[int] = []
    holder: dict[str, Any] = {}

    async def _sleep(delay: float) -> None:
        delays.append(delay)
        await asyncio.sleep(0)
        if len(delays) >= 4:
            subs.stop_listen(holder["handle"])

    @asynccontextmanager
    async def _ends_immediately(
        session: Any,
        *,
        resources_list_changed: bool,
        prompts_list_changed: bool = False,
        resource_subscriptions: Any = (),
    ) -> Any:
        entries.append(1)
        queue: asyncio.Queue[Any] = asyncio.Queue()
        queue.put_nowait(None)
        yield _FakeSubscription(queue)

    subs = DownstreamSubscriptions(
        schedule_primitives_refresh=lambda handle: refreshed.append(handle.mcp.id),
        fire_resource_updated=lambda handle, uri: None,
        listen_factory=_ends_immediately,
        reconnect_delay_seconds=1.0,
        max_reconnect_delay_seconds=8.0,
        stable_stream_seconds=60.0,
        sleep=_sleep,
    )
    handle = _handle(session=object(), era="modern", caps=_caps())
    holder["handle"] = handle
    await subs.subscribe(handle, "file:///a.txt")
    for _ in range(100):
        if len(delays) >= 4:
            break
        await asyncio.sleep(0)
    assert delays == [1.0, 2.0, 4.0, 8.0]
    # Every short graceful close recaptures once, so a longer gap cannot
    # leave the inventory stale.
    assert len(entries) == 4
    assert len(refreshed) == 4
    await subs.stop_and_join_listen(handle)
