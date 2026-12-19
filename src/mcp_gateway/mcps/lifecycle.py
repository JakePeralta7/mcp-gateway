"""Reconcile/ownership loop extracted from ``McpManager`` (OOP-13 F1).

``McpLifecycle`` owns the desired-state diff, lease acquisition, the
start/stop loop, and the per-handle connection attempt
(``run_connection`` + ``watch_connection``) that used to live on the manager.
``McpManager`` keeps ``_connect``/``_disconnect`` (task installation and
teardown seams) and exposes the public lifecycle names as one-statement
delegates, so it stays the facade.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any, Protocol

from mcp import ClientSession
from mcp.types import EmptyResult, PingRequest

from mcp_gateway.config import settings
from mcp_gateway.db.models import Mcp
from mcp_gateway.mcps import leases
from mcp_gateway.mcps.attempt_diagnostics import PHASE_FAILURE_CODES, diagnostic_for_exception
from mcp_gateway.mcps.catalog import McpCatalogEntry
from mcp_gateway.mcps.connection import McpConnection, McpConnectionFailed
from mcp_gateway.mcps.connection_runner import McpConnectionRunner
from mcp_gateway.mcps.diagnostics import McpDiagnostic, preflight_container
from mcp_gateway.mcps.handle import McpHandle, McpStatus
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerRuntime,
    ContainerStartFailed,
    ImageNotAvailable,
    ImagePullFailed,
    McpEndpointNotReady,
)
from mcp_gateway.mcps.subscriptions import DownstreamSubscriptions
from mcp_gateway.metrics import record_mcp_connection_event, set_mcp_status, set_owned_leases
from mcp_gateway.runtime_identity import REPLICA_ID

logger = logging.getLogger(__name__)


def _is_teardown_noise(exc: BaseException) -> bool:
    """True when a cancelled connection task's outcome is expected noise.

    anyio task-group teardown can wrap the cancellation (and transport
    errors) in a BaseExceptionGroup, which the plain
    'except CancelledError, Exception' tuple does not catch. Only groups
    whose leaves are all cancellations/exceptions qualify; anything else
    (e.g. a SystemExit leaf) still propagates.
    """
    if isinstance(exc, BaseExceptionGroup):
        return all(_is_teardown_noise(child) for child in exc.exceptions)
    return isinstance(exc, (asyncio.CancelledError, Exception))


class McpLifecycleHost(Protocol):
    """Narrow host surface ``McpLifecycle`` drives on the manager (OOP-13 F1)."""

    _handles: dict[int, McpHandle]
    _lock: asyncio.Lock
    _session_factory: Any
    _owned_ids: set[int] | None
    runtime: ContainerRuntime
    _subscriptions: DownstreamSubscriptions
    _connection_runner: McpConnectionRunner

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

    def _fire_resource_updated(self, handle: McpHandle, original_uri: str) -> None: ...

    def _launch_config(
        self,
        mcp: Mcp,
        ws_slug: str = "",
        volume_name: str | None = None,
        *,
        include_persistent: bool = True,
    ) -> ContainerConfig: ...

    def _validate_transport(self, mcp: Mcp, cfg: ContainerConfig) -> None: ...

    def _create_connection(
        self,
        mcp: Mcp,
        cfg: ContainerConfig,
        name: str,
        ws_slug: str = "",
        *,
        tools_list_changed_handler: Callable[[], None] | None = None,
        resources_list_changed_handler: Callable[[], None] | None = None,
        prompts_list_changed_handler: Callable[[], None] | None = None,
        resource_updated_handler: Callable[[str], None] | None = None,
    ) -> McpConnection: ...

    def _catalog_entry(self, mcp: Mcp) -> McpCatalogEntry | None: ...

    async def _record_event(
        self,
        *,
        mcp_id: int,
        operation: str,
        diagnostic: McpDiagnostic,
        started_at: float | None,
        finished_at: float | None,
        tool_count: int | None = None,
        retry_at: float | None = None,
    ) -> None: ...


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

    # -- connection attempt ------------------------------------------------

    async def cancel_connection(self, handle: McpHandle) -> None:
        """Cancel and join a handle's connection task.

        anyio wraps task-group teardown (including our own cancellation) in
        a BaseExceptionGroup, which a plain except tuple does not catch.
        Groups whose leaves are all cancellations/transport errors are
        ignored; anything else still propagates.
        """
        task = handle._task
        handle._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError, Exception:  # noqa: BLE001 - shutdown must not fail here
            pass
        except BaseExceptionGroup as exc:
            if not _is_teardown_noise(exc):
                raise
            logger.debug("connection teardown raised; ignoring", exc_info=True)

    async def run_connection(self, handle: McpHandle) -> None:
        """Run one connection attempt for ``handle`` (moved from the manager)."""
        m = handle.mcp
        cfg: ContainerConfig | None = None
        handle.attempt_id = str(time.time_ns())
        handle.started_at = time.time()
        handle.finished_at = None
        handle.container_status = None
        try:
            cfg = self._host._launch_config(m, handle.ws_slug, handle.volume_name)
        except Exception as exc:  # noqa: BLE001 - launch-config failure recorded on the handle
            await self._fail_attempt(
                handle,
                McpDiagnostic(
                    code="invalid_container_config",
                    message=f"Invalid container config: {exc}",
                    phase="preflight",
                ),
                "connect",
                handle.started_at,
            )
            return

        handle.phase = "preflight"
        runtime_diag = await self._host.runtime.preflight(cfg)
        if runtime_diag is not None:
            await self._fail_attempt(handle, runtime_diag, "connect", handle.started_at)
            return

        preflight = preflight_container(cfg)
        if not preflight.ok:
            await self._fail_attempt(handle, preflight.diagnostic, "connect", preflight.started_at)
            return

        # The MCP's own env vars are injected into the container via its launch
        # spec; the docker child itself is isolated from the gateway's
        # environment by scrub_gateway_env() inside the connection template.
        try:
            handle.phase = "image_pull"
            self._host._validate_transport(m, cfg)
            handle.phase = "run"

            conn = self._host._create_connection(
                m,
                cfg,
                handle.container_name,
                handle.ws_slug,
                tools_list_changed_handler=(
                    lambda: self._host._connection_runner.schedule_tools_refresh(handle)
                ),
                resources_list_changed_handler=(
                    lambda: self._host._connection_runner.schedule_primitives_refresh(handle)
                ),
                prompts_list_changed_handler=(
                    lambda: self._host._connection_runner.schedule_primitives_refresh(handle)
                ),
                resource_updated_handler=lambda uri: self._host._fire_resource_updated(handle, uri),
            )
            async with conn.connect() as result:
                handle.session = result.session
                handle.era = result.era
                handle.protocol_version = result.protocol_version
                handle.list_ttl_ms = result.list_ttl_ms
                handle.list_cache_scope = result.list_cache_scope

                entry = self._host._catalog_entry(m)
                await self._host._connection_runner.finalize_tools(
                    handle,
                    result.tools,
                    entry.tool_annotations if entry else {},
                )
                self._host._connection_runner.finalize_primitives(handle, result.primitives)

                handle.mark_connected(result.session)
                handle.phase = "connected"
                handle.error = None
                set_mcp_status(handle.ws_slug, handle.slug, 1)
                record_mcp_connection_event(handle.ws_slug, handle.slug, "connect", "ok")
                handle.diagnostic_code = result.diagnostic.code
                handle.diagnostic_message = result.diagnostic.message
                handle.container_status = "running"
                handle.finished_at = time.time()
                handle.last_seen = time.time()
                handle.attempts = 0

                # Agent-edge resource subscriptions (T30b): replay the
                # desired downstream set onto this fresh session (legacy
                # subscribe calls / modern listen filter) before serving.
                await self._host._subscriptions.start_session(handle)

                await self._host._record_event(
                    mcp_id=m.id,
                    operation="connect",
                    diagnostic=result.diagnostic,
                    started_at=handle.started_at,
                    finished_at=handle.finished_at,
                    tool_count=len(handle.tools),
                )
                logger.info("mcp %s connected (%d tools)", m.name, len(handle.tools))

                # Race a deliberate disconnect (_stop) against the transport
                # watchdog AND the transport read-stream closure: the SDK's
                # stdio_client does not signal when the downstream process
                # dies, and its dispatcher simply stops on EOF without
                # unwinding the session context, so without the closure
                # signal a crashed MCP would hang in "connected" forever
                # whenever the heartbeat watchdog is disabled (interval 0).
                stop_task = asyncio.create_task(handle._stop.wait())
                watch_task = asyncio.create_task(self.watch_connection(handle, handle.session))
                waiters = [stop_task, watch_task]
                closed = getattr(result, "closed", None)
                if closed is not None:
                    waiters.append(asyncio.create_task(closed.wait()))
                try:
                    await asyncio.wait(
                        waiters,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for task in waiters:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*waiters, return_exceptions=True)
                    # The session is ending: stop consuming its listen
                    # stream. The desired-subscription set survives for
                    # the reconnect restore (see DownstreamSubscriptions).
                    self._host._subscriptions.stop_session(handle)
        except asyncio.CancelledError:
            raise
        except (McpConnectionFailed, ImageNotAvailable, ImagePullFailed) as exc:
            diag = diagnostic_for_exception(exc, cfg, handle.phase)
            await self._fail_attempt(handle, diag, "connect", handle.started_at)
        except (ContainerStartFailed, McpEndpointNotReady) as exc:
            diag = diagnostic_for_exception(exc, cfg, handle.phase)
            await self._fail_attempt(handle, diag, "connect", handle.started_at)
        except Exception as exc:  # noqa: BLE001 - run failure recorded as a connect diagnostic
            if not handle._stop.is_set():
                code = PHASE_FAILURE_CODES.get(handle.phase, "run_failed")
                await self._fail_attempt(
                    handle,
                    diagnostic_for_exception(exc, cfg, handle.phase, code),
                    "connect",
                    handle.started_at,
                )
                logger.warning("mcp %s failed: %s", m.name, exc)
        finally:
            # Stop + join the listen driver on EVERY exit path (fix round
            # 1): pre-connect-wait exceptions and cancellation never reach
            # the inner wait-finally stop. The desired-subscription set
            # survives for the reconnect restore.
            await self._host._subscriptions.end_session(handle)
            if handle.status not in ("failed", "stopped"):
                if handle._stop.is_set():
                    handle.mark_stopped()
                else:
                    # Unexpected exit: not a deliberate disconnect (nothing set
                    # _stop), so treat it as a failure, schedule a backoff
                    # retry, and record a connection event instead of parking
                    # the MCP in "stopped" forever.
                    diagnostic = McpDiagnostic(
                        code="disconnected",
                        message="MCP disconnected unexpectedly.",
                        phase="disconnected",
                        status="error",
                        executable=cfg.image_ref() if cfg is not None else None,
                        container=({"image": cfg.image_ref()} if cfg is not None else None),
                    )
                    handle.record_failure(diagnostic)
                    await self._host._record_event(
                        mcp_id=handle.mcp.id,
                        operation="connect",
                        diagnostic=diagnostic,
                        started_at=handle.started_at,
                        finished_at=handle.finished_at,
                        retry_at=handle.reconnect_at,
                    )
                    logger.warning("mcp %s exited unexpectedly; will retry", m.name)
            set_mcp_status(
                handle.ws_slug,
                handle.slug,
                1 if handle.status == "connected" else (0 if handle.status == "stopped" else -1),
            )
            # The session is gone, so this handle contributes no visible
            # tools any more (the _disconnect path already fired for
            # deliberate stops; coalescing absorbs the duplicate here).
            self._host._fire_tools_changed()

    async def watch_connection(self, handle: McpHandle, session: ClientSession) -> None:
        """Return when the downstream connection is lost.

        Periodically probes the MCP: a legacy-era ping (the spec-2026-07-28
        modern era removed ``ping``, so a modern handle is re-probed with
        ``server/discover`` at its negotiated version instead -- bounded by
        the SDK's discover timeout, not the heartbeat timeout). Over stdio
        the SDK offers no process-exit signal at all, so this probe is the
        only way the manager notices a crashed MCP; over http it also
        covers a server that stops answering without closing the stream.
        Disabled when the interval is 0.
        """
        interval = settings.mcp_heartbeat_interval_seconds
        if interval <= 0:
            await handle._stop.wait()
            return
        timeout = settings.mcp_heartbeat_timeout_seconds
        while True:
            await asyncio.sleep(interval)
            if handle.container_name:
                try:
                    status = await self._host.runtime.inspect(handle.container_name)
                    if status is not None and status.healthy is False:
                        logger.warning("mcp %s container is unhealthy", handle.mcp.name)
                        return
                except Exception:  # noqa: BLE001 - ping remains the liveness signal
                    logger.debug("container health check skipped", exc_info=True)
            try:
                if handle.era == "modern":
                    version = session.protocol_version
                    if version is None:
                        return
                    await session.send_discover(version)
                else:
                    await session.send_request(
                        PingRequest(),
                        EmptyResult,
                        request_read_timeout_seconds=timeout,
                    )
                handle.last_seen = time.time()
            except Exception:  # noqa: BLE001  connection lost
                return

    async def _fail_attempt(
        self,
        handle: McpHandle,
        diagnostic: McpDiagnostic,
        operation: str,
        started_at: float | None,
    ) -> None:
        handle.record_failure(diagnostic)
        set_mcp_status(handle.ws_slug, handle.slug, -1)
        record_mcp_connection_event(handle.ws_slug, handle.slug, operation, "error")
        await self._host._record_event(
            mcp_id=handle.mcp.id,
            operation=operation,
            diagnostic=diagnostic,
            started_at=started_at,
            finished_at=handle.finished_at,
            retry_at=handle.reconnect_at,
        )
