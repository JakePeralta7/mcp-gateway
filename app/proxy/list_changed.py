"""Per-session ``notifications/tools/list_changed`` emission (T27b).

The manager fires one ``tools changed`` hook whenever its connected-handle
tool sets may have moved (connect finalisation, downstream refresh,
disconnect). This module turns that single seam into per-client-session
notifications without leaking across agents:

* Each registered session remembers the exact visible tool-name set it last
  listed (or was baselined with). Visibility is the gatekeeper's
  RBAC-filtered catalog for that session's principal -- in search exposure
  mode that is pinned tools + the two synthetics, so hidden-tool churn
  correctly stays silent.
* A hook tick recomputes every registered session's visible set and
  compares it with the remembered set. Only sessions whose set actually
  changed are notified, and only once per change: the baseline advances
  when the change is detected, so a client that refetches on its own (or a
  repeated no-op tick) produces no spurious notification.
* Bursts coalesce per session: while a check is pending (inside the
  coalesce window) further ticks are absorbed, and the pending check
  recomputes the latest set before deciding. A tick landing while a
  check is already past its sleep (inside the recompute or the send)
  marks the entry dirty instead of being dropped, and the check's exit
  schedules exactly one follow-up -- a long burst can therefore never
  end on an intermediate state with the final change undelivered.
* A failing send drops only that session's entry and never propagates --
  one broken client cannot block the others or the manager loop.
* Entries whose session has not listed or called within the entry TTL
  (default 1800s, the SDK transport's idle-session timeout) are evicted
  on the next tick, bounding registry growth from dead connections. An
  evicted-but-live client simply re-registers on its next request and
  misses at most the changes in between (bounded false negative).

Sessions are per-connection state of THIS replica: entries live in the
gateway server instance and senders ride the connection that registered
them. There is deliberately no cross-replica broadcast -- a session
attached to another replica is notified by that replica when its own
lease-owned handles change.

Sender callables are built by the gateway server: legacy-era sessions use
``ServerSession.send_tool_list_changed`` (standalone stream), modern-era
(2026-07-28) sessions publish a ``ToolsListChanged`` event on the
principal-tagged subscription bus below, because at that era the SDK
forbids bare list_changed notifications outside a ``subscriptions/listen``
stream the client opened.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.metrics import (
    record_list_changed_notification,
    record_list_changed_sessions,
    record_list_changed_visibility_coalesced,
    record_list_changed_visibility_query,
)
from app.proxy.rbac import AgentPrincipal

logger = logging.getLogger(__name__)

#: Default per-session coalescing window (seconds). Changes detected inside
#: one window collapse to at most one notification per session. 0.25s keeps
#: reconcile bursts (several MCPs reconnecting on one tick) to a single
#: refetch while staying imperceptible to clients. Inject a different
#: window (tests use ~0) via the gateway server constructor.
LIST_CHANGED_COALESCE_WINDOW_SECONDS = 0.25

#: How long a registered session may stay silent (no tools/list or
#: tools/call) before its entry is evicted on the next tick. Matches the
#: SDK streamable-HTTP session idle timeout default ("auto" = 1800s in
#: mcp 2.3): a session that quiet is being torn down by the transport
#: anyway. 0 disables eviction.
LIST_CHANGED_ENTRY_TTL_SECONDS = 1800.0

#: Upper bound on concurrent DB-backed visibility recomputes per notifier.
#: Three notifiers exist (tools/resources/prompts), so the default keeps at
#: most 12 checks on the database pool (5+20) and leaves the rest for ordinary
#: request traffic. This is a resilience backstop: coalescing below means a
#: hook storm costs at most one recompute per principal per generation, and
#: the semaphore keeps even a pathological principal fan-out from draining
#: the pool.
LIST_CHANGED_MAX_CONCURRENT_CHECKS = 4

#: Bounded retries when a cached recompute is invalidated by a newer hook
#: while it is awaited. After this the caller keeps the latest result; the
#: dirty flag schedules a trailing check, so no update is lost either way.
_MAX_VISIBLE_RESOLVE_ATTEMPTS = 3

VisibleNamesProvider = Callable[[AgentPrincipal], Awaitable[Iterable[str]]]
Sender = Callable[[], Awaitable[None]]


def session_key(session: Any) -> str:
    """Stable per-connection key for a ``ServerSession`` proxy.

    The SDK builds a fresh ``ServerSession`` per inbound request, but every
    proxy for one client connection wraps the same ``Connection``
    (``session._connection``, pinned by the FastMCP contract tests). The
    transport session id, when the transport assigns one (sessionful HTTP),
    is the natural key; otherwise fall back to the connection object's
    identity, which stays valid while an entry holds a sender bound to a
    session wrapping it.
    """
    connection = getattr(session, "_connection", None)
    session_id = getattr(connection, "session_id", None)
    if session_id:
        return f"session:{session_id}"
    if connection is not None:
        return f"connection:{id(connection)}"
    return f"session:{id(session)}"


@dataclass
class _SessionEntry:
    principal: AgentPrincipal
    sender: Sender
    visible: frozenset[str] | None = None
    task: asyncio.Task[None] | None = None
    # True once the check is past its coalesce sleep (recomputing or sending).
    # Only then can a tick's input be stale: during the sleep the check reads
    # the state at wake time, so a tick then is absorbed without a follow-up.
    in_flight: bool = False
    # Set by schedule_check when a tick arrives while this entry is in
    # flight; honoured in _check_entry's finally, which schedules exactly one
    # follow-up check.
    dirty: bool = False
    last_seen: float = 0.0


@dataclass(frozen=True)
class _VisibleSnapshot:
    """One cached visible-name set, tagged with what produced it."""

    generation: int
    epoch: int
    names: frozenset[str]


@dataclass(frozen=True)
class _VisibleFlight:
    """The single in-flight visibility recompute for one principal."""

    task: asyncio.Task[frozenset[str]]
    generation: int
    epoch: int


class ListChangedNotifier:
    """Diffs per-session visible sets and emits coalesced list_changed.

    ``visible_provider`` resolves a principal to its current visible tool
    names (the gatekeeper seam). All public methods are safe to call from
    the manager hook and request handlers; scheduling never awaits a send.

    Visibility recomputes are shared per principal, not per session: one
    manager hook advances a generation, and every session with the same
    principal joins a single DB-backed flight for that generation (sessions
    of one agent are the common fan-out). A per-principal epoch is bumped
    whenever a session rebaselines from a fresh list, so a client refetch
    invalidates cached results exactly like it rebaselines the entry. At
    most ``max_concurrent_checks`` provider calls run at once, so a hook
    storm can queue checks but never drain the SQLAlchemy pool.
    """

    def __init__(
        self,
        visible_provider: VisibleNamesProvider,
        *,
        coalesce_window_seconds: float = LIST_CHANGED_COALESCE_WINDOW_SECONDS,
        entry_ttl_seconds: float = LIST_CHANGED_ENTRY_TTL_SECONDS,
        max_concurrent_checks: int = LIST_CHANGED_MAX_CONCURRENT_CHECKS,
        label: str = "unknown",
        sleep: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._visible_provider = visible_provider
        self._window = max(0.0, coalesce_window_seconds)
        self._entry_ttl = max(0.0, entry_ttl_seconds)
        self._label = label
        # Injectable event-loop seams so tests drive coalescing and TTL
        # eviction deterministically instead of sleeping on wall time.
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self._entries: dict[str, _SessionEntry] = {}
        # One generation per schedule_check tick: a cached visible set is
        # only reused for the same generation, so every hook re-reads.
        self._generation = 0
        # Per-principal invalidation epoch, bumped on a fresh list baseline.
        self._epochs: dict[tuple[int, int | None], int] = {}
        self._visible_cache: dict[tuple[int, int | None], _VisibleSnapshot] = {}
        self._visible_flights: dict[tuple[int, int | None], _VisibleFlight] = {}
        self._check_slots = asyncio.Semaphore(max(1, max_concurrent_checks))

    @property
    def session_count(self) -> int:
        return len(self._entries)

    def _principal_key(self, principal: AgentPrincipal) -> tuple[int, int | None]:
        return (principal.agent_id, principal.workspace_id)

    def register(
        self,
        key: str,
        principal: AgentPrincipal,
        sender: Sender,
        *,
        visible: Iterable[str] | None = None,
    ) -> None:
        """Register (or refresh) one session connection.

        ``visible`` is the set the session has just listed; passing it
        rebaselines the entry, which is what makes a client-side refetch
        suppress a pending notification. ``None`` keeps any existing
        baseline (registration from tools/call) or records "not yet
        baselined": the first detected change then only establishes the
        baseline, silently -- a session that never listed has no stale
        catalog to invalidate.
        """
        entry = self._entries.get(key)
        names = frozenset(visible) if visible is not None else None
        if entry is None:
            self._entries[key] = _SessionEntry(
                principal=principal,
                sender=sender,
                visible=names,
                last_seen=self._clock(),
            )
        else:
            entry.principal = principal
            entry.sender = sender
            entry.last_seen = self._clock()
            if names is not None:
                entry.visible = names
        if names is not None:
            # A fresh list is an authoritative baseline: invalidate any cached
            # recompute for this principal so a pending check cannot diff a
            # pre-refetch snapshot against the new baseline and double-notify.
            principal_key = self._principal_key(principal)
            self._epochs[principal_key] = self._epochs.get(principal_key, 0) + 1
        record_list_changed_sessions(self._label, len(self._entries))

    def unregister(self, key: str) -> None:
        self._entries.pop(key, None)
        record_list_changed_sessions(self._label, len(self._entries))

    def schedule_check(self) -> None:
        """Queue a coalesced visibility check for every registered session.

        Synchronous and non-blocking by design: the manager hook calls this
        and returns immediately. Sessions with a check already pending
        absorb the tick (burst coalescing); the pending check recomputes
        the latest visible set when it runs. Each tick advances the
        generation, which is what invalidates the shared per-principal
        recompute cache.
        """
        self._generation += 1
        self._evict_stale()
        for key in list(self._entries):
            entry = self._entries[key]
            if entry.task is not None and not entry.task.done():
                # Absorb into the pending check -- but only remember the tick
                # once the check has passed its sleep: while sleeping it will
                # read the latest state on wake, so a follow-up would be pure
                # duplicate work. Past the sleep its inputs are snapshotted,
                # so the dirty flag buys one trailing check and the final
                # change is never lost.
                if entry.in_flight:
                    entry.dirty = True
                continue
            entry.dirty = False
            entry.task = asyncio.create_task(self._check_entry(key))

    def _evict_stale(self) -> None:
        if self._entry_ttl <= 0:
            return
        now = self._clock()
        stale = [
            key for key, entry in self._entries.items() if now - entry.last_seen > self._entry_ttl
        ]
        if not stale:
            return
        live_principals = {
            self._principal_key(entry.principal)
            for key, entry in self._entries.items()
            if key not in stale
        }
        for key in stale:
            self._entries.pop(key, None)
        for principal_key in [*self._visible_cache, *self._epochs]:
            if principal_key not in live_principals and principal_key not in self._visible_flights:
                self._visible_cache.pop(principal_key, None)
                self._epochs.pop(principal_key, None)
        record_list_changed_sessions(self._label, len(self._entries))
        logger.debug("evicted %d stale list_changed session(s)", len(stale))

    async def flush(self) -> None:
        """Await all currently pending checks (tests / graceful shutdown).

        Loops because a check exiting with its dirty flag set schedules
        one follow-up task; flushing must drain those too.
        """
        while True:
            tasks = [
                entry.task
                for entry in self._entries.values()
                if entry.task is not None and not entry.task.done()
            ]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _resolve_visible(self, principal: AgentPrincipal) -> frozenset[str]:
        """Current visible names, shared per principal within one generation.

        Sessions of the same agent join one provider flight instead of each
        opening their own DB session; the result is cached until the next
        hook generation or a fresh-list epoch bump. The provider call is
        bounded by the notifier's concurrency slots and never runs while a
        check is sleeping (the sleep happens before this is called).
        """
        principal_key = self._principal_key(principal)
        for _attempt in range(_MAX_VISIBLE_RESOLVE_ATTEMPTS):
            generation = self._generation
            epoch = self._epochs.get(principal_key, 0)
            cached = self._visible_cache.get(principal_key)
            if cached is not None and cached.generation == generation and cached.epoch == epoch:
                record_list_changed_visibility_coalesced(self._label, "cached")
                return cached.names
            flight = self._visible_flights.get(principal_key)
            if (
                flight is None
                or flight.task.done()
                or flight.generation != generation
                or flight.epoch != epoch
            ):
                flight = _VisibleFlight(
                    task=asyncio.create_task(
                        self._run_visible_provider(principal, principal_key, generation, epoch)
                    ),
                    generation=generation,
                    epoch=epoch,
                )
                self._visible_flights[principal_key] = flight
            else:
                record_list_changed_visibility_coalesced(self._label, "single_flight")
            # Shield the shared flight: one waiter being cancelled must not
            # cancel the recompute other sessions are awaiting.
            names = await asyncio.shield(flight.task)
            if self._generation == generation and self._epochs.get(principal_key, 0) == epoch:
                return names
            # A newer hook or refetch landed while awaiting. Retry against the
            # current state; the caller's dirty flag is the final backstop.
        return names

    async def _run_visible_provider(
        self,
        principal: AgentPrincipal,
        principal_key: tuple[int, int | None],
        generation: int,
        epoch: int,
    ) -> frozenset[str]:
        try:
            async with self._check_slots:
                record_list_changed_visibility_query(self._label)
                names = frozenset(await self._visible_provider(principal))
            # Tag with the state the query started under: if a hook advanced
            # the generation meanwhile, this result must not satisfy it.
            self._visible_cache[principal_key] = _VisibleSnapshot(
                generation=generation, epoch=epoch, names=names
            )
            return names
        finally:
            current = asyncio.current_task()
            flight = self._visible_flights.get(principal_key)
            if flight is not None and flight.task is current:
                del self._visible_flights[principal_key]
                if principal_key not in {
                    self._principal_key(entry.principal) for entry in self._entries.values()
                }:
                    self._visible_cache.pop(principal_key, None)
                    self._epochs.pop(principal_key, None)

    async def _check_entry(self, key: str) -> None:
        current = asyncio.current_task()
        try:
            if self._window > 0:
                await self._sleep(self._window)
            entry = self._entries.get(key)
            if entry is None:
                return
            entry.in_flight = True
            try:
                visible = await self._resolve_visible(entry.principal)
            except Exception:  # noqa: BLE001 - a failed diff never breaks the loop
                logger.warning(
                    "list_changed visibility recompute failed; skipping session",
                    exc_info=True,
                )
                return
            # The entry may have been replaced/dropped while awaiting.
            entry = self._entries.get(key)
            if entry is None:
                return
            if entry.visible is None:
                entry.visible = visible
                return
            if visible == entry.visible:
                return
            # Advance the baseline before sending: a failed send drops the
            # entry anyway, and a successful one must not re-fire on the
            # next tick.
            entry.visible = visible
            try:
                await entry.sender()
            except Exception:  # noqa: BLE001 - isolate the failing session
                logger.warning(
                    "tools/list_changed send failed; dropping session entry",
                    exc_info=True,
                )
                self._entries.pop(key, None)
            else:
                record_list_changed_notification(self._label)
        finally:
            entry = self._entries.get(key)
            if entry is not None and entry.task is current:
                entry.task = None
                entry.in_flight = False
                if entry.dirty:
                    # A tick arrived while this check was recomputing or
                    # sending (past the coalesce sleep, so the pending
                    # check may have diffed/sent an intermediate state).
                    # Schedule exactly one follow-up; it re-sleeps the
                    # window and diffs the then-current set against the
                    # baseline this check advanced.
                    entry.dirty = False
                    entry.task = asyncio.create_task(self._check_entry(key))


class SubscriptionBus(Protocol):
    """The slice of the SDK subscription bus the listen handler needs."""

    async def publish_for(self, principal_key: tuple[int, int | None], event: Any) -> None:
        """Deliver ``event`` only to listen streams tagged for this principal."""
        ...


@dataclass
class _TaggedListener:
    principal_key: tuple[int, int | None] | None
    listener: Callable[[Any], None]


@dataclass
class PrincipalTaggedBus:
    """In-process subscription bus filtered by subscribing principal.

    The SDK's ``ListenHandler`` subscribes one listener per
    ``subscriptions/listen`` stream and delivers every published event that
    matches the stream's filter -- with no notion of which agent opened the
    stream. Publishing a bare ``ToolsListChanged`` would therefore ping
    every modern client on the replica, including agents whose visible set
    did not change (spurious) and leaking change timing across agents.

    This bus tags each subscription with the principal active when the
    listen handler registered it (the handler subscribes synchronously in
    the listen request's task, where the gateway's auth contextvar carries
    that client's principal) and delivers ``publish_for`` events only to
    matching tags.

    Deliberately no publish deduplication here (T27b fix 1): the notifier
    advances a session's baseline before it publishes, so a bus-side
    dedupe window could silently drop a second genuine change whose
    baseline is already advanced -- the trailing-change loss this bus must
    never cause. Duplicates are bounded by the number of sessions sharing
    one principal and are harmless idempotent refetch triggers.
    """

    principal_provider: Callable[[], AgentPrincipal | None]
    _listeners: dict[object, _TaggedListener] = field(default_factory=dict)

    def _principal_key(self) -> tuple[int, int | None] | None:
        principal = self.principal_provider()
        if principal is None:
            return None
        return (principal.agent_id, principal.workspace_id)

    def subscribe(self, listener: Callable[[Any], None]) -> Callable[[], None]:
        token = object()
        self._listeners[token] = _TaggedListener(
            principal_key=self._principal_key(), listener=listener
        )

        def unsubscribe() -> None:
            self._listeners.pop(token, None)

        return unsubscribe

    async def publish(self, event: Any) -> None:
        """Broadcast to every listener (SDK bus protocol; unused by the gateway)."""
        for tagged in list(self._listeners.values()):
            self._deliver(tagged, event)

    async def publish_for(self, principal_key: tuple[int, int | None], event: Any) -> None:
        """Deliver ``event`` only to streams tagged for ``principal_key``."""
        for tagged in list(self._listeners.values()):
            if tagged.principal_key == principal_key:
                self._deliver(tagged, event)

    @staticmethod
    def _deliver(tagged: _TaggedListener, event: Any) -> None:
        try:
            tagged.listener(event)
        except Exception:  # noqa: BLE001 - one bad stream never starves others
            logger.exception("subscription listener raised; continuing")

    @property
    def listener_count(self) -> int:
        return len(self._listeners)
