"""Policy-based access control: resolve an agent's tool grants from the DB."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from ipaddress import ip_address, ip_network
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mcp_gateway.db.models import Agent, Policy
from mcp_gateway.metrics import (
    record_grant_cache_hit,
    record_grant_cache_miss,
    record_notifier_reconnect,
    set_notifier_healthy,
)

logger = logging.getLogger(__name__)

_ALL = "*"


def permission_matches(
    perm: Any, mcp_id: int, tool_name: str, tool_class: str | None = None
) -> bool:
    """Whether one PolicyPermission row grants (mcp_id, tool_name) (D5).

    Single matcher shared by grant resolution and the gatekeeper HITL
    webhook lookup: (a) exact tool_name match (any tool_class), (b)
    tool_name NULL + tool_class equal to the tool's classified class,
    (c) legacy tool_name NULL + tool_class NULL (whole-MCP wildcard),
    (d) legacy '*' tool_name (whole-MCP wildcard; tool_class ignored).

    '*' + tool_class cannot be created via the policies API anymore (400);
    a pre-existing legacy row with that spelling keeps whole-MCP semantics
    here and in resolve_grant, so matcher and resolver agree.
    """
    if getattr(perm, "mcp_id", None) != mcp_id:
        return False
    perm_tool_name = getattr(perm, "tool_name", None)
    if perm_tool_name == _ALL:
        return True
    if perm_tool_name:
        return perm_tool_name == tool_name
    perm_tool_class = getattr(perm, "tool_class", None)
    if perm_tool_class is None:
        return True
    return tool_class is not None and perm_tool_class == tool_class


#: Backstop TTL (seconds) when no config store is available. The registered
#: default for ``rbac_cache_ttl`` is also 30: policy mutations invalidate
#: across replicas via NOTIFY (see ``notify_grant_cache_invalidated``), so the
#: TTL only bounds staleness if a notification is missed.
_DEFAULT_GRANT_CACHE_TTL = 30.0

#: Postgres NOTIFY channel broadcasting grant-cache invalidations. The payload
#: is a comma-separated list of agent ids, or ``*`` for "clear everything"
#: (used when the id list would overflow the NOTIFY payload limit, and for
#: unparseable payloads — clearing is always the safe direction).
GRANT_INVALIDATION_CHANNEL = "mcp_gateway_policy_grants"
_MAX_NOTIFY_PAYLOAD = 1000


async def _get_grant_cache_ttl(db: AsyncSession | None = None) -> float:
    """Get grant cache TTL from the DB-backed config store.

    The store keeps an in-memory snapshot refreshed on every config change, so
    no per-call query is needed. ``db`` is retained for call-site compatibility.
    """
    from mcp_gateway.config_store import ConfigStore

    try:
        return float(ConfigStore.instance().get("rbac_cache_ttl", _DEFAULT_GRANT_CACHE_TTL))
    except RuntimeError, TypeError, ValueError:
        return _DEFAULT_GRANT_CACHE_TTL


@dataclass(frozen=True)
class AllowedIPEntry:
    label: str
    cidr: str
    enabled: bool = True


@dataclass(frozen=True)
class AgentPrincipal:
    """Identity attached to an authenticated MCP request."""

    agent_id: int
    agent_name: str
    workspace_id: int | None = None


@dataclass(frozen=True)
class Grant:
    """Everything an agent may call: a set of (mcp_id, tool_name) pairs.

    `tool_name == "*"` grants the entire MCP; allowed_classes / hitl_classes
    hold (mcp_id, tool_class) class grants (D5) matched against the
    classified tool class. The effective permission is the union across
    all of the agent policies.
    """

    agent_id: int
    agent_name: str
    allowed: frozenset[tuple[int, str]]
    hitl_tools: frozenset[tuple[int, str]] = field(default_factory=frozenset)
    allowed_classes: frozenset[tuple[int, str]] = field(default_factory=frozenset)
    hitl_classes: frozenset[tuple[int, str]] = field(default_factory=frozenset)
    allowed_ips: frozenset[AllowedIPEntry] = field(default_factory=frozenset)
    policy_version: str = ""

    def allows(self, mcp_id: int, tool_name: str, tool_class: str | None = None) -> bool:
        if (mcp_id, tool_name) in self.allowed or (mcp_id, _ALL) in self.allowed:
            return True
        return tool_class is not None and (mcp_id, tool_class) in self.allowed_classes

    def requires_hitl(self, mcp_id: int, tool_name: str, tool_class: str | None = None) -> bool:
        if (mcp_id, tool_name) in self.hitl_tools or (mcp_id, _ALL) in self.hitl_tools:
            return True
        return tool_class is not None and (mcp_id, tool_class) in self.hitl_classes

    def check_ip(self, agent_ip: str | None) -> bool:
        """Return True if the agent IP is allowed, or if no IP restrictions exist."""
        if not self.allowed_ips:
            return True
        if agent_ip is None:
            return False
        try:
            addr = ip_address(agent_ip)
        except ValueError:
            return False
        for entry in self.allowed_ips:
            if not entry.enabled:
                continue
            try:
                network = ip_network(entry.cidr, strict=False)
                if addr in network:
                    return True
            except ValueError:
                continue
        return False


async def get_agent_with_grants(db: AsyncSession, agent_id: int) -> Agent | None:
    stmt = (
        select(Agent)
        .options(selectinload(Agent.policies).selectinload(Policy.permissions))
        .where(Agent.id == agent_id)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def _compute_policy_version(agent: Agent) -> str:
    """Compute a deterministic hash of the agent's effective policies.

    Changes to policy membership, permissions, or allowed_ips will change this
    version, ensuring the grant cache is invalidated and audit logs capture
    the policy state at decision time.
    """
    import hashlib

    parts: list[str] = []
    for policy in agent.policies:
        if policy.workspace_id != agent.workspace_id:
            continue
        # Policy identity + permissions + allowed_ips
        perm_keys = tuple(
            sorted(
                (
                    p.mcp_id,
                    p.tool_name if p.tool_name else _ALL,
                    getattr(p, "tool_class", None) or "",
                    p.requires_hitl,
                )
                for p in policy.permissions
            )
        )
        ip_keys = tuple(
            sorted(
                (ip.get("label", ""), ip.get("cidr", ""), ip.get("enabled", True))
                for ip in policy.allowed_ips or []
            )
        )
        parts.append(f"{policy.id}:{perm_keys}:{ip_keys}")
    combined = "|".join(sorted(parts))
    return hashlib.sha256(combined.encode()).hexdigest()[:16]


class GrantCache:
    """Process-local grant cache: agent_id -> (expires_at, Grant).

    One instance backs the whole process; tests (and the cross-replica
    notifier below) can hold separate instances to model a second replica.
    The lock is recreated when the running loop changes, mirroring
    ``ConfigStore`` — tests drive several event loops sequentially.
    """

    def __init__(self) -> None:
        self._entries: dict[int, tuple[float, Grant]] = {}
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock_loop is not loop:
            self._lock_loop = loop
            self._lock = asyncio.Lock()
        if self._lock is None:
            raise RuntimeError("grant-cache lock is not initialized")
        return self._lock

    async def get(self, agent_id: int) -> Grant | None:
        async with self._get_lock():
            cached = self._entries.get(agent_id)
            if cached is None:
                return None
            expires_at, grant = cached
            if expires_at > time.monotonic():
                return grant
            del self._entries[agent_id]
            return None

    async def put(self, agent_id: int, grant: Grant, ttl_seconds: float) -> None:
        async with self._get_lock():
            self._entries[agent_id] = (time.monotonic() + ttl_seconds, grant)

    async def invalidate(self, agent_ids: Iterable[int]) -> None:
        async with self._get_lock():
            for agent_id in agent_ids:
                self._entries.pop(agent_id, None)

    def invalidate_sync(self, agent_ids: Iterable[int] | None) -> None:
        """Invalidate without the lock (event-loop thread only).

        ``None`` clears the whole cache. Dict pops are atomic under the GIL
        and this only runs on the owning loop (scheduled by the notifier), so
        it cannot interleave halfway through another coroutine's update.
        """
        if agent_ids is None:
            self._entries.clear()
            return
        for agent_id in agent_ids:
            self._entries.pop(agent_id, None)

    def __len__(self) -> int:
        return len(self._entries)


#: The process-wide grant cache used by :func:`resolve_grant` by default.
_default_grant_cache = GrantCache()


async def resolve_grant(db: AsyncSession, agent: Agent, cache: GrantCache | None = None) -> Grant:
    cache = cache if cache is not None else _default_grant_cache
    # Check cache first
    cached_grant = await cache.get(agent.id)
    if cached_grant is not None:
        record_grant_cache_hit(str(agent.workspace_id or ""))
        return cached_grant

    # Cache miss - compute grant
    record_grant_cache_miss(str(agent.workspace_id or ""))
    allowed: set[tuple[int, str]] = set()
    hitl_tools: set[tuple[int, str]] = set()
    allowed_classes: set[tuple[int, str]] = set()
    hitl_classes: set[tuple[int, str]] = set()
    allowed_ips: set[AllowedIPEntry] = set()
    for policy in agent.policies:
        if policy.workspace_id != agent.workspace_id:
            continue
        for perm in policy.permissions:
            perm_tool_class = getattr(perm, "tool_class", None)
            if not perm.tool_name and perm_tool_class is not None:
                allowed_classes.add((perm.mcp_id, perm_tool_class))
                if perm.requires_hitl:
                    hitl_classes.add((perm.mcp_id, perm_tool_class))
                continue
            key = (perm.mcp_id, perm.tool_name if perm.tool_name else _ALL)
            allowed.add(key)
            if perm.requires_hitl:
                hitl_tools.add(key)
        for ip_entry in policy.allowed_ips or []:
            allowed_ips.add(
                AllowedIPEntry(
                    label=ip_entry["label"],
                    cidr=ip_entry["cidr"],
                    enabled=ip_entry.get("enabled", True),
                )
            )
    policy_version = _compute_policy_version(agent)
    grant = Grant(
        agent_id=agent.id,
        agent_name=agent.name,
        allowed=frozenset(allowed),
        hitl_tools=frozenset(hitl_tools),
        allowed_classes=frozenset(allowed_classes),
        hitl_classes=frozenset(hitl_classes),
        allowed_ips=frozenset(allowed_ips),
        policy_version=policy_version,
    )

    # Store in cache
    ttl = await _get_grant_cache_ttl(db)
    await cache.put(agent.id, grant, ttl)

    return grant


async def invalidate_grant_cache(agent_id: int) -> None:
    """Invalidate the local grant cache for a specific agent."""
    await _default_grant_cache.invalidate([agent_id])


async def invalidate_grant_cache_for_agents(agent_ids: Iterable[int]) -> None:
    """Invalidate the local grant cache for several agents at once.

    Every mutation that can change a grant (policy membership/permissions/
    allowed_ips) must call this AFTER committing, so a stale grant cannot
    outlive the change by the cache TTL (M1) on this replica — and
    :func:`notify_grant_cache_invalidated` right after it, so other replicas
    drop their copies immediately instead of waiting out the TTL.
    """
    await _default_grant_cache.invalidate(agent_ids)


def clear_grant_cache() -> None:
    """Clear the entire local grant cache."""
    _default_grant_cache.invalidate_sync(None)


def _notification_payload(agent_ids: Iterable[int]) -> str:
    payload = ",".join(str(int(agent_id)) for agent_id in agent_ids)
    if not payload or len(payload) > _MAX_NOTIFY_PAYLOAD:
        return "*"
    return payload


def _parse_notification_payload(payload: str) -> list[int] | None:
    """Parse a NOTIFY payload into agent ids; ``None`` means clear everything."""
    text_payload = (payload or "").strip()
    if not text_payload or text_payload == _ALL:
        return None
    try:
        return [int(part) for part in text_payload.split(",") if part.strip()]
    except ValueError:
        logger.warning("Ignoring malformed grant-invalidation payload %r", payload)
        return None


async def notify_grant_cache_invalidated(db: AsyncSession, agent_ids: Iterable[int]) -> None:
    """Broadcast a grant invalidation to every replica via Postgres NOTIFY.

    Call AFTER the mutation has committed on ``db`` (the local invalidation
    has already happened). The notify runs in its own short transaction on
    the same session, so delivery happens on that commit. Fail-open: a lost
    notification only delays convergence to the TTL backstop, never blocks
    the admin mutation that already succeeded.
    """
    payload = _notification_payload(agent_ids)
    try:
        await db.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": GRANT_INVALIDATION_CHANNEL, "payload": payload},
        )
        await db.commit()
    except Exception:  # noqa: BLE001 - TTL backstop bounds staleness
        logger.warning(
            "grant-cache NOTIFY failed; other replicas converge at TTL",
            exc_info=True,
        )
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001 - rollback is best-effort after a failed refresh
            pass


class GrantCacheNotifier:
    """LISTENer that drops cached grants when another replica mutates policy.

    Hybrid posture (mirrors ``ResourceNotifier``; D23):

    * NOTIFY is the fast path -- a delivered invalidation drops the named
      agents (or everything for ``*``) immediately;
    * a poll fallback clears the cache on an interval bounded by the grant
      TTL, so a missed notification still converges within the TTL window;
    * on (re)connect the cache is re-inspected (cleared), because
      notifications emitted while the LISTEN connection was down were never
      delivered. Clearing is safe: the next ``resolve_grant`` lazily
      recomputes from the DB.

    Fail-open start: if the listener cannot be established immediately the
    poll/reconnect loops keep running in the background (the TTL backstop
    also remains), so a startup problem never blocks the gateway.
    """

    def __init__(
        self,
        cache: GrantCache,
        *,
        health_interval: float = 5.0,
        poll_interval: float | None = None,
    ) -> None:
        self._cache = cache
        self._connection: Any = None
        self._raw_driver: Any = None
        self._started = False
        self._stopping = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._engine: Any = None
        self._owns_engine = False
        self._health_interval = health_interval
        self._poll_interval_override = poll_interval
        self._listen_task: asyncio.Task[None] | None = None
        self._poll_task: asyncio.Task[None] | None = None

    @staticmethod
    def _poll_interval_for_ttl(ttl: float) -> float:
        """Poll fallback interval (seconds) for a grant-cache TTL.

        ``min(30, ttl)``: the poll never exceeds the TTL staleness bound the
        operator configured, and it is capped at the 30s registered default
        so raising ``rbac_cache_ttl`` for cache efficiency cannot silently
        widen the revocation-latency window beyond 30s. A non-positive TTL
        (cache already expiring immediately) falls back to the default;
        polling at 0 would spin.
        """
        try:
            value = float(ttl)
        except TypeError, ValueError:
            return _DEFAULT_GRANT_CACHE_TTL
        if value <= 0:
            return _DEFAULT_GRANT_CACHE_TTL
        return min(_DEFAULT_GRANT_CACHE_TTL, value)

    async def _next_poll_interval(self) -> float:
        if self._poll_interval_override is not None:
            return self._poll_interval_override
        return self._poll_interval_for_ttl(await _get_grant_cache_ttl())

    async def start(self, engine) -> None:
        """Open the dedicated LISTEN connection and start reconnect/poll loops.

        Fail-open: the initial connection is attempted synchronously so
        ``start()`` returning means the listener is (usually) already live;
        if it cannot be established the background loops keep retrying
        (reconnect with backoff, poll fallback) instead of blocking boot.
        """
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        # LISTEN isolation: dedicated NullPool engine so the held connection
        # never drains the main pool.
        from mcp_gateway.db.session import make_listen_engine

        listen_engine = make_listen_engine(engine)
        self._owns_engine = listen_engine is not None
        self._engine = listen_engine if listen_engine is not None else engine
        self._started = True
        set_notifier_healthy(GRANT_INVALIDATION_CHANNEL, False)
        try:
            await self._open_listener()
        except Exception:  # noqa: BLE001 - the loops below keep retrying
            logger.warning(
                "Grant-cache invalidation listener unavailable at startup; "
                "relying on poll fallback and retrying in the background",
                exc_info=True,
            )
            await self._close_connection()
        self._listen_task = asyncio.create_task(self._listen_loop())
        self._poll_task = asyncio.create_task(self._poll_loop())
        logger.info(
            "Grant-cache invalidation listener started on channel %s",
            GRANT_INVALIDATION_CHANNEL,
        )

    async def stop(self) -> None:
        self._started = False
        self._stopping = True
        for task in (self._listen_task, self._poll_task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError, Exception:  # noqa: BLE001 - shutting down
                pass
        self._listen_task = None
        self._poll_task = None
        driver = self._raw_driver
        self._raw_driver = None
        if driver is not None:
            try:
                await driver.remove_listener(GRANT_INVALIDATION_CHANNEL, self._on_notification)
            except Exception:  # noqa: BLE001 - listener cleanup is best-effort on disconnect
                pass
        await self._close_connection()
        set_notifier_healthy(GRANT_INVALIDATION_CHANNEL, False)
        if self._owns_engine and self._engine is not None:
            try:
                await self._engine.dispose()
            except Exception:  # noqa: BLE001 - shutting down
                pass
            self._engine = None
            self._owns_engine = False

    async def _close_connection(self) -> None:
        connection = self._connection
        self._connection = None
        self._raw_driver = None
        if connection is not None:
            try:
                await connection.close()
            except Exception:  # noqa: BLE001 - connection close is best-effort on disconnect
                pass

    # -- listener lifecycle ------------------------------------------------

    async def _listen_loop(self) -> None:
        """Keep the LISTEN connection alive, reconnecting with backoff.

        Mirrors ``ResourceNotifier``: asyncpg does not surface a dead LISTEN
        connection, so a cheap round-trip every ``health_interval`` detects
        the drop and triggers a reconnect (1s -> 30s backoff). Each
        (re)open re-inspects the cache (see ``_open_listener``).
        """
        backoff = 1.0
        while not self._stopping:
            try:
                if self._connection is None:
                    await self._open_listener()
                backoff = 1.0
                while not self._stopping:
                    await asyncio.sleep(self._health_interval)
                    if self._connection is None:
                        raise RuntimeError("health-check connection is not established")
                    await self._connection.execute(text("SELECT 1"))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fail open and try again
                logger.warning(
                    "Grant-cache invalidation listener disconnected; reconnecting in %.1fs",
                    backoff,
                    exc_info=True,
                )
                record_notifier_reconnect(GRANT_INVALIDATION_CHANNEL)
                set_notifier_healthy(GRANT_INVALIDATION_CHANNEL, False)
                await self._close_connection()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _open_listener(self) -> None:
        if self._engine is None:
            raise RuntimeError("listener engine is not configured")
        connection = await self._engine.connect()
        try:
            raw = await connection.get_raw_connection()
            driver = raw.driver_connection
            await driver.add_listener(GRANT_INVALIDATION_CHANNEL, self._on_notification)
        except Exception:
            await connection.close()
            raise
        self._connection = connection
        self._raw_driver = driver
        set_notifier_healthy(GRANT_INVALIDATION_CHANNEL, True)
        logger.info(
            "Listening for grant-cache invalidations on %s",
            GRANT_INVALIDATION_CHANNEL,
        )
        # Re-inspect on (re)connect: notifications emitted while disconnected
        # were missed, so drop every cached grant and let the next resolve
        # recompute it from the DB.
        self._reinspect()

    def _reinspect(self) -> None:
        """Drop all cached grants (event-loop thread only; see GrantCache)."""
        self._cache.invalidate_sync(None)

    # -- polling fallback --------------------------------------------------

    async def _poll_loop(self) -> None:
        while not self._stopping:
            await asyncio.sleep(await self._next_poll_interval())
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - next tick will retry
                logger.warning("Failed to poll grant-cache expiry", exc_info=True)

    async def _poll_once(self) -> None:
        """Poll tick: clear cached grants without needing a NOTIFY.

        Grants have no revision row to compare against, so converging means
        forcing lazy recomputation on next use -- the same re-inspection as
        on reconnect, just on the poll cadence (bounded by the grant TTL).
        """
        self._reinspect()

    def _apply(self, agent_ids: list[int] | None) -> None:
        self._cache.invalidate_sync(agent_ids)

    def apply_payload(self, payload: str) -> None:
        """Apply one notification payload synchronously (tests / local path)."""
        self._apply(_parse_notification_payload(payload))

    def _on_notification(
        self,
        _connection: object,
        _pid: int,
        _channel: str,
        payload: str,
    ) -> None:
        """Asyncpg listener callback (runs on the listener connection)."""
        agent_ids = _parse_notification_payload(payload)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._apply(agent_ids)
        else:  # pragma: no cover - listener runs on the owning loop
            loop.call_soon_threadsafe(self._apply, agent_ids)


#: Process-wide notifier wired to the default grant cache.
grant_notifier = GrantCacheNotifier(_default_grant_cache)
