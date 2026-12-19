"""Reconcile/ownership loop extracted from ``McpManager`` (OOP-13 F1).

``McpLifecycle`` owns the desired-state diff, lease acquisition and the
start/stop loop that used to live on the manager. ``McpManager`` keeps the
connection attempt (``_connect``/``_disconnect``/``_run``/watchdog) and exposes
the public lifecycle names as one-statement delegates, so it stays the facade.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Protocol

from mcp_gateway.db.models import Mcp
from mcp_gateway.mcps import leases
from mcp_gateway.mcps.handle import McpHandle, McpStatus
from mcp_gateway.mcps.runtime import ContainerRuntime
from mcp_gateway.metrics import set_owned_leases
from mcp_gateway.runtime_identity import REPLICA_ID

logger = logging.getLogger(__name__)


class McpLifecycleHost(Protocol):
    """Narrow host surface ``McpLifecycle`` drives on the manager (OOP-13 F1)."""

    _handles: dict[int, McpHandle]
    _lock: asyncio.Lock
    _session_factory: Any
    _owned_ids: set[int] | None
    runtime: ContainerRuntime

    def _names(self, mcp: Mcp) -> tuple[str, str, str, str]: ...

    def _desired_key(self, mcp: Mcp) -> str: ...

    async def _connect(self, handle: McpHandle) -> None: ...

    async def _disconnect(
        self,
        handle: McpHandle,
        status: McpStatus = McpStatus.STOPPED,
        drop_volume: bool = False,
    ) -> None: ...

    def _fire_tools_changed(self) -> None: ...


class McpLifecycle:
    """Desired-state reconciliation, lease ownership and the tick loop.

    Moved verbatim from ``McpManager`` (same lease order, log lines and
    exception swallowing); only the receiver changed to the host, so behavior
    is unchanged and the manager no longer owns the loop.
    """

    def __init__(self, host: McpLifecycleHost) -> None:
        self._host = host
        self.tick_interval = 5.0
        self._tick_task: asyncio.Task[Any] | None = None
        self._started = False

    @property
    def started(self) -> bool:
        """Whether :meth:`start` completed (used by the /readyz readiness probe)."""
        return self._started

    # -- reconciliation ---------------------------------------------------

    async def reconcile(self, mcps: list[Mcp], *, owned_ids: set[int] | None = None) -> None:
        """Diff desired DB state against running handles.

        ``owned_ids`` limits actions to MCPs leased by this replica. Handles for
        non-owned MCPs are left untouched: losing a lease must never tear down a
        container that another replica is about to adopt.
        """
        if owned_ids is not None:
            self._host._owned_ids = set(owned_ids)
        async with self._host._lock:
            rows = {m.id: m for m in mcps}
            desired = {mid: m for mid, m in rows.items() if m.enabled}
            # Disabled MCPs with a local handle still need a lease so their
            # teardown is owned by exactly one replica.
            manageable = set(desired) | (set(self._host._handles) & set(rows))
            owned = manageable if owned_ids is None else set(owned_ids) & manageable

            for mid, handle in list(self._host._handles.items()):
                mcp = rows.get(mid)
                if not handle.volume_name:
                    _, _, _, handle.volume_name = self._host._names(handle.mcp)
                if mcp is None:
                    # The row is gone: delete_mcp() has already tried to drop
                    # the volume, possibly from a non-owning replica while this
                    # container was still running. Stop the container and drop
                    # the volume here too so it cannot be orphaned.
                    await self._host._disconnect(handle, status=McpStatus.STOPPED, drop_volume=True)
                    self._host._handles.pop(mid, None)
                    continue
                if mid not in owned:
                    # Another replica owns this MCP right now; do not mutate it.
                    continue
                if not mcp.enabled:
                    # Disabling is reversible. Stop the runtime, keep the data.
                    await self._host._disconnect(handle, status=McpStatus.STOPPED)
                    self._host._handles.pop(mid, None)
                    continue
                desired_key = self._host._desired_key(mcp)
                if handle.desired_key != desired_key:
                    await self._host._disconnect(handle, status=McpStatus.FAILED)
                    # Adopt the new desired state and retry promptly instead
                    # of parking a config-changed handle in "failed" with no
                    # reconnect deadline.
                    # Keep the original volume name and workspace namespace;
                    # only the MCP slug and container name follow an MCP rename.
                    ws_slug, slug, cname, _ = self._host._names(mcp)
                    handle.mcp = mcp
                    handle.desired_key = desired_key
                    handle.ws_slug = ws_slug
                    handle.slug = slug
                    handle.container_name = cname
                    handle.reconnect_at = 0.0

            for mcp in desired.values():
                if mcp.id not in owned:
                    continue
                existing_handle = self._host._handles.get(mcp.id)
                if existing_handle is None:
                    ws_slug, slug, cname, volume = self._host._names(mcp)
                    new_handle = McpHandle(
                        mcp=mcp,
                        slug=slug,
                        ws_slug=ws_slug,
                        desired_key=self._host._desired_key(mcp),
                        container_name=cname,
                        volume_name=volume,
                    )
                    self._host._handles[mcp.id] = new_handle
                    await self._host._connect(new_handle)
                elif (
                    existing_handle.status == "failed"
                    and existing_handle.reconnect_at is not None
                    and time.time() >= existing_handle.reconnect_at
                ):
                    await self._host._connect(existing_handle)
        # End-of-reconcile seam (T27b fix 1): tick() always ends by
        # calling reconcile(), so this fires exactly once per tick,
        # unconditionally. It is the only firing point that sees
        # lease-loss (owned_ids shrank: the non-owned handle above is
        # deliberately left untouched, so neither _disconnect nor
        # _finalize runs) -- and, via the per-session diff, grant-only
        # visibility changes land here too, at most one tick interval
        # later. Cost: one coalesced visibility recompute per
        # registered session per tick; unchanged sets stay silent.
        self._host._fire_tools_changed()

    async def tick(self) -> None:
        """Reconcile on a timer; reconnects failed MCPs with backoff."""
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        factory = self._host._session_factory
        if factory is None:
            raise RuntimeError("session_factory is not configured")
        async with factory() as db:
            result = await db.execute(select(Mcp).options(selectinload(Mcp.workspace)))
            mcps = list(result.scalars().all())

        owned_ids: set[int] = set()
        # Include handles for disabled MCPs so their teardown is leased too.
        # Handles for deleted rows are excluded: lease acquisition would fail
        # the FK, and one such id would abort the whole batch UPSERT below.
        # Reconcile still stops those containers without dropping data.
        row_ids = {m.id for m in mcps}
        lease_ids = {m.id for m in mcps if m.enabled} | (set(self._host._handles) & row_ids)
        try:
            owned_ids = await leases.acquire_many(factory, lease_ids, REPLICA_ID)
        except Exception:  # noqa: BLE001 - fail closed for every MCP this tick
            logger.warning("Could not renew runtime leases (batch)", exc_info=True)
        self._host._owned_ids = set(owned_ids)
        set_owned_leases(REPLICA_ID, len(owned_ids))
        await self.reconcile(mcps, owned_ids=owned_ids)

    async def start(self) -> None:
        if self._started:
            # Idempotent: a second start must not spawn a second tick task
            # (the lifespan is the only caller today, but re-entry is cheap
            # to guard and duplicate ticks would double lease renewal).
            return
        await self.tick()
        await self._sweep_orphans()
        self._tick_task = asyncio.create_task(self._tick_loop())
        self._started = True

    async def _sweep_orphans(self) -> None:
        """Remove gateway-prefixed containers with no local handle or live lease.

        This runs once after the first successful tick. It is intentionally
        best-effort: if lease state cannot be read, nothing is removed.
        """
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        factory = self._host._session_factory
        if factory is None:
            return
        try:
            active = await leases.active_mcp_ids(factory)
            async with factory() as db:
                result = await db.execute(select(Mcp).options(selectinload(Mcp.workspace)))
                rows = list(result.scalars().all())
            names = {h.container_name for h in self._host._handles.values() if h.container_name}
            names.update(self._host._names(m)[2] for m in rows if m.id in active)
        except Exception:  # noqa: BLE001 - startup must not fail on cleanup
            logger.warning("Skipping MCP container sweep", exc_info=True)
            return
        await self.sweep_containers(names)

    async def sweep_containers(self, keep: set[str]) -> None:
        """Remove stale gateway containers not present in ``keep``."""
        try:
            prefixed = await self._host.runtime.list_containers("mcp-gw-")
        except Exception:  # noqa: BLE001 - cleanup is best-effort
            logger.warning("Could not list MCP containers for sweep", exc_info=True)
            return
        for name in prefixed:
            if name.startswith("mcp-gw-") and name not in keep:
                try:
                    await self._host.runtime.remove(name)
                except Exception:  # noqa: BLE001 - best-effort cleanup
                    logger.debug("orphan container cleanup skipped for %s", name)

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(self.tick_interval)
            try:
                await self.tick()
            except Exception:  # pragma: no cover
                logger.exception("mcp reconcile tick failed")

    async def shutdown(self) -> None:
        self._started = False
        self._host._owned_ids = set()
        if self._tick_task is not None:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError, Exception:  # noqa: BLE001 - shutdown must not fail here
                pass
        factory = self._host._session_factory

        # Fail closed: if leases cannot be read, leave runtimes alone rather
        # than risk tearing down a container another replica now owns.
        owned: set[int] = set()
        if factory is not None:
            try:
                owned = await leases.owned_now(factory, list(self._host._handles), REPLICA_ID)
            except Exception:  # noqa: BLE001 - shutdown lease release is best-effort
                logger.warning("Could not confirm MCP runtime leases on shutdown", exc_info=True)

        async with self._host._lock:
            for mid, handle in list(self._host._handles.items()):
                if mid in owned:
                    await self._host._disconnect(handle, status=McpStatus.STOPPED)

        if factory is not None:
            try:
                await leases.release_all(factory, REPLICA_ID)
            except Exception:  # noqa: BLE001 - shutdown must stay best-effort
                logger.warning("Could not release MCP runtime leases", exc_info=True)
        set_owned_leases(REPLICA_ID, 0)
