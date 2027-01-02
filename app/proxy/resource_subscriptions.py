"""Agent-edge resource subscription registry with downstream refcounting (T30b).

Legacy-era agents subscribe per session connection to namespaced resource
URIs (resources/subscribe names the full gw.{ws}.{mcp}+{original} URI; modern
clients never reach that wire method -- the SDK runner answers -32601 for it
at 2026-07-28 even with a handler registered, T29 section 2.3). Downstream
sessions are shared across every agent on this replica, so the gateway holds
exactly ONE downstream subscription per (owner handle, original URI) while at
least one agent session is subscribed, and releases it when the last
subscriber leaves.

This module is the pure bookkeeping half: visibility rechecks, sender
construction, and downstream subscribe/unsubscribe calls stay with the
gateway server, which drives the transitions this registry reports:

* acquire() returns True exactly on the 0-to-1 downstream transition;
* release()/drop_session() return the (mcp_id, original_uri) keys whose
  refcount reached zero (the caller releases those downstream);
* notify_updated() fans out to subscribed sessions only, re-running the
  caller's authorization check per subscriber at notification time. A
  subscriber that lost visibility (or whose send fails) is dropped and its
  downstream refcount released through the same transition reporting.

Dead-session cleanup: drop_session() for explicit teardown, plus TTL eviction
(swept on every mutating call) mirroring the list_changed entry TTL -- an
evicted-but-live client simply re-subscribes on its next request and misses
at most the updates in between.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.proxy.rbac import AgentPrincipal

logger = logging.getLogger(__name__)

#: How long a subscribed session may stay silent (no subscribe/unsubscribe/
#: list/read touching the registry) before its subscriptions are evicted on
#: the next registry call. Matches the list_changed entry TTL rationale
#: (the SDK transport idle-session timeout is 1800s in mcp 2.3).
RESOURCE_SUBSCRIPTION_ENTRY_TTL_SECONDS = 1800.0

#: Per-subscriber send callable: delivers the namespaced URI to one session.
Sender = Callable[[str], Awaitable[None]]

#: Authorization recheck at notification time: (principal, namespaced uri).
Authorizer = Callable[[AgentPrincipal, str], Awaitable[bool]]

#: Downstream release key: (owner mcp id, original uri).
DownstreamKey = tuple[int, str]


@dataclass
class _SessionSubs:
    principal: AgentPrincipal
    sender: Sender
    uris: set[str] = field(default_factory=set)
    last_seen: float = 0.0


class ResourceSubscriptionRegistry:
    """Per-session subscriptions + downstream refcounts (one replica/process)."""

    def __init__(
        self,
        *,
        entry_ttl_seconds: float = RESOURCE_SUBSCRIPTION_ENTRY_TTL_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._entry_ttl = max(0.0, entry_ttl_seconds)
        # Injectable clock seam: tests advance TTL eviction without sleeping.
        self._clock = clock or time.monotonic
        self._sessions: dict[str, _SessionSubs] = {}
        # namespaced uri -> downstream key, recorded at acquire time so
        # releases work even after the owner handle has gone away.
        self._downstream_key: dict[str, DownstreamKey] = {}
        self._refcounts: dict[DownstreamKey, int] = {}

    @property
    def session_count(self) -> int:
        return len(self._sessions)

    def subscription_count(self, namespaced_uri: str) -> int:
        return sum(1 for entry in self._sessions.values() if namespaced_uri in entry.uris)

    def downstream_refcount(self, mcp_id: int, original_uri: str) -> int:
        return self._refcounts.get((mcp_id, original_uri), 0)

    def _evict_stale(self, *, except_key: str | None = None) -> list[DownstreamKey]:
        if self._entry_ttl <= 0:
            return []
        now = self._clock()
        stale = [
            key
            for key, entry in self._sessions.items()
            if key != except_key and now - entry.last_seen > self._entry_ttl
        ]
        released: list[DownstreamKey] = []
        for key in stale:
            released.extend(self._drop_session_locked(key))
        if stale:
            logger.debug("evicted %d stale resource-subscription session(s)", len(stale))
        return released

    def _drop_session_locked(self, session_key: str) -> list[DownstreamKey]:
        entry = self._sessions.pop(session_key, None)
        if entry is None:
            return []
        released: list[DownstreamKey] = []
        for namespaced_uri in entry.uris:
            key = self._downstream_key.get(namespaced_uri)
            if key is None:
                continue
            remaining = self._refcounts.get(key, 0) - 1
            if remaining > 0:
                self._refcounts[key] = remaining
            else:
                self._refcounts.pop(key, None)
                released.append(key)
        return released

    def sweep(self) -> list[DownstreamKey]:
        """Evict TTL-stale sessions; downstream keys reaching zero.

        Called by the gateway at handler entry so eviction releases are
        forwarded downstream instead of being lost inside acquire/release.
        """
        return self._evict_stale()

    def acquire(
        self,
        session_key: str,
        principal: AgentPrincipal,
        sender: Sender,
        *,
        namespaced_uri: str,
        mcp_id: int,
        original_uri: str,
    ) -> bool:
        """Subscribe one session; True iff this is the first downstream holder.

        Idempotent per (session, uri): a repeat subscribe from the same
        session refreshes the entry and reports False (no new downstream
        subscription). The caller performs the downstream subscribe when
        True is returned and rolls back via release() on failure.
        """
        entry = self._sessions.get(session_key)
        if entry is None:
            entry = _SessionSubs(principal=principal, sender=sender, last_seen=self._clock())
            self._sessions[session_key] = entry
        entry.principal = principal
        entry.sender = sender
        entry.last_seen = self._clock()
        if namespaced_uri in entry.uris:
            return False
        key = (mcp_id, original_uri)
        self._downstream_key[namespaced_uri] = key
        entry.uris.add(namespaced_uri)
        count = self._refcounts.get(key, 0) + 1
        self._refcounts[key] = count
        return count == 1

    def _release_locked(self, session_key: str, *, namespaced_uri: str) -> list[DownstreamKey]:
        entry = self._sessions.get(session_key)
        if entry is None or namespaced_uri not in entry.uris:
            return []
        entry.uris.discard(namespaced_uri)
        key = self._downstream_key.get(namespaced_uri)
        if key is None:
            return []
        remaining = self._refcounts.get(key, 0) - 1
        if remaining > 0:
            self._refcounts[key] = remaining
            return []
        self._refcounts.pop(key, None)
        return [key]

    def release(self, session_key: str, *, namespaced_uri: str) -> list[DownstreamKey]:
        """Unsubscribe one session from one URI; downstream keys reaching zero."""
        entry = self._sessions.get(session_key)
        if entry is None:
            return []
        entry.last_seen = self._clock()
        return self._release_locked(session_key, namespaced_uri=namespaced_uri)

    def drop_session(self, session_key: str) -> list[DownstreamKey]:
        """Remove every subscription of one session (dead-session cleanup)."""
        return self._drop_session_locked(session_key)

    def touch(self, session_key: str) -> None:
        """Refresh one entry liveness stamp (list/read traffic)."""
        entry = self._sessions.get(session_key)
        if entry is not None:
            entry.last_seen = self._clock()

    async def notify_updated(
        self,
        namespaced_uri: str,
        *,
        authorize: Authorizer,
    ) -> list[DownstreamKey]:
        """Fan one downstream update out to still-authorized subscribers.

        A subscriber that fails the authorization recheck (grant revoked,
        search mode, handle gone) loses only this uri; a subscriber whose
        send raises is dropped entirely (dead session). Refcounts reaching
        zero are returned for downstream release.
        """
        released: list[DownstreamKey] = list(self._evict_stale())
        for key in list(self._sessions):
            entry = self._sessions.get(key)
            if entry is None or namespaced_uri not in entry.uris:
                continue
            try:
                authorized = await authorize(entry.principal, namespaced_uri)
            except Exception:  # noqa: BLE001 - a failed recheck never fans out
                logger.warning("resource update authorization recheck failed", exc_info=True)
                authorized = False
            if not authorized:
                # Visibility lost for THIS uri only: drop just it; other
                # subscriptions of the session stay (rechecked per event).
                released.extend(self._release_locked(key, namespaced_uri=namespaced_uri))
                continue
            try:
                await entry.sender(namespaced_uri)
            except Exception:  # noqa: BLE001 - one dead session never starves others
                logger.warning("resource updated send failed; dropping session", exc_info=True)
                released.extend(self._drop_session_locked(key))
        return released
