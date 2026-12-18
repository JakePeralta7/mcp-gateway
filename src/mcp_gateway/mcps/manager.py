"""Downstream MCP lifecycle manager.

Owns one persistent MCP client session per enabled MCP. Each MCP runs as its
own Docker container, reached over one of two transports selected by the
launch spec: ``stdio`` (spawned via ``docker run -i --rm`` as the stdio child,
the default) or ``http`` (started detached via ``docker run -d`` and dialled
over Streamable HTTP). The manager reconciles running sessions against the
desired state in the DB, exposes the aggregated tool catalog, and proxies tool
calls to the owning MCP.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.subscriptions import (
    ListenNotSupportedError,
    SubscriptionLost,
)
from mcp.client.subscriptions import (
    listen as _sdk_listen,
)
from mcp.shared.subscriptions import (
    PromptsListChanged,
    ResourcesListChanged,
    ResourceUpdated,
)
from mcp.types import (
    CallToolResult,
    EmptyResult,
    GetPromptResult,
    InputRequiredResult,
    PingRequest,
    Prompt,
    ReadResourceResult,
    Resource,
    ResourceTemplate,
    Tool,
    ToolAnnotations,
)

from mcp_gateway.config import settings
from mcp_gateway.db import session as db_session
from mcp_gateway.db.models import Mcp, McpConnectionEvent
from mcp_gateway.db.retry import run_with_fresh_session
from mcp_gateway.mcps import launch, leases
from mcp_gateway.mcps.ca_bundle import (
    CONTAINER_CA_DIR,
    CONTAINER_CA_PATH,
    ca_env_vars,
    default_bundle_path,
)
from mcp_gateway.mcps.catalog import McpCatalogEntry, apply_egress_proxy_env
from mcp_gateway.mcps.connection import (
    McpConnection,
    McpConnectionFailed,
    resolve_http_endpoint,
)
from mcp_gateway.mcps.diagnostics import (
    McpDiagnostic,
    McpPreflightResult,
    preflight_container,
    resolve_env,
)
from mcp_gateway.mcps.errors import McpImagePullFailed, McpImageUnavailable
from mcp_gateway.mcps.handle import McpHandle, container_name, data_volume_name, mcp_slug
from mcp_gateway.mcps.primitives import (
    PrimitivesCapture,
    capture_primitives,
    is_namespaceable_uri,
)
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerMount,
    ContainerRuntime,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ContainerVolume,
    ImageNotAvailable,
    ImagePullFailed,
    McpEndpointNotReady,
    get_runtime,
    runs_in_container,
)
from mcp_gateway.mcps.runtime.registry import (
    resolve_transport_adapter,
    validate_transport_registry,
)
from mcp_gateway.mcps.tool_annotations import (
    apply_annotations,
    classify_tool_class,
    false_to_true_flips,
)
from mcp_gateway.metrics import (
    record_mcp_connection_event,
    set_mcp_status,
    set_owned_leases,
)
from mcp_gateway.runtime_identity import REPLICA_ID

logger = logging.getLogger(__name__)

_PHASE_FAILURE_CODES = {
    "run": "run_failed",
    "container_start": "container_start_failed",
    "initialize": "initialize_failed",
    "list_tools": "list_tools_failed",
}


@asynccontextmanager
async def _modern_listen(
    session: Any,
    *,
    resources_list_changed: bool = False,
    prompts_list_changed: bool = False,
    resource_subscriptions: tuple[str, ...] = (),
) -> AsyncIterator[Any]:
    """Open one modern-era downstream subscriptions/listen stream (T30b G11).

    Thin wrapper over the SDK listen() entry point (itself built on session
    privates -- task group / stamp / dispatcher) so tests can substitute a
    fake factory on the manager instance. Entering sends the listen request
    and yields the Subscription once acked; exiting ends the stream. The
    filter is per-stream: changing the watched URI set means re-listening
    (the manager driver does exactly that).
    """
    async with _sdk_listen(
        session,
        resources_list_changed=resources_list_changed,
        prompts_list_changed=prompts_list_changed,
        resource_subscriptions=resource_subscriptions,
    ) as subscription:
        yield subscription


# Downstream tool-name charset per SEP-986 (mirrored by the SDK's
# ``mcp.shared.tool_name_validation``): the installed ``mcp.types.Tool``
# accepts any string, so the gateway must validate itself before a name
# this untrusted is embedded in the ``{ws}__{mcp}__{tool}`` namespace.
_DOWNSTREAM_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
_MAX_NAMESPACED_TOOL_NAME_LEN = 128


def _invalid_tool_name_reason(tool_name: str, ws_slug: str, slug: str) -> str | None:
    """Why ``tool_name`` cannot be namespaced safely, or None when it can."""
    if not _DOWNSTREAM_TOOL_NAME_RE.fullmatch(tool_name):
        return (
            f"downstream tool name {tool_name!r} is empty, over 128 chars, or "
            "contains characters outside [A-Za-z0-9._-]"
        )
    namespaced_len = len(f"{ws_slug}__{slug}__{tool_name}")
    if namespaced_len > _MAX_NAMESPACED_TOOL_NAME_LEN:
        return (
            f"namespaced tool name for {tool_name!r} is {namespaced_len} chars, "
            f"over the {_MAX_NAMESPACED_TOOL_NAME_LEN}-char limit"
        )
    return None


def _tool_definition_hash(tool: Tool) -> str:
    """Hash the agent-visible definition of one tool (rug-pull tripwire)."""
    payload = {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.input_schema,
        "annotations": (
            tool.annotations.model_dump(by_alias=True, exclude_none=True)
            if tool.annotations is not None
            else None
        ),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _definition_hash(definition: Any) -> str:
    """Hash one SDK definition model (rug-pull baseline, T30a storage)."""
    payload = definition.model_dump(by_alias=True, exclude_none=True)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def diagnostic_for_exception(
    exc: Exception, cfg: ContainerConfig, phase: str, generic_code: str | None = None
) -> McpDiagnostic:
    """Map a launch/connection exception to a structured diagnostic.

    ``phase`` is the phase the caller was in; ``generic_code`` refines the
    fallback for unexpected errors (connect uses phase-specific codes, test
    always uses ``run_failed``).
    """
    if isinstance(exc, McpConnectionFailed):
        return exc.diagnostic
    if isinstance(exc, ImageNotAvailable):
        code = "image_not_found"
    elif isinstance(exc, ImagePullFailed):
        code = "image_pull_failed"
    elif isinstance(exc, ContainerRuntimeTimeout):
        code = "runtime_timeout"
    elif isinstance(exc, (ContainerStartFailed, McpEndpointNotReady)):
        code = (
            "container_start_failed"
            if isinstance(exc, ContainerStartFailed)
            else "container_not_ready"
        )
    else:
        code = generic_code or "run_failed"
    image = cfg.image_ref()
    return McpDiagnostic(
        code=code,
        message=str(exc),
        phase=phase,
        executable=image,
        container={"image": image},
    )


class McpManager:
    def __init__(self, runtime: ContainerRuntime | None = None) -> None:
        # Boot validation: fail fast (instead of at first launch) when a
        # registered transport adapter cannot be resolved.
        validate_transport_registry()
        self._handles: dict[int, McpHandle] = {}
        self._lock = asyncio.Lock()
        self.runtime: ContainerRuntime = runtime or get_runtime()
        self.reconnect_delay = 5.0
        self.tick_interval = 5.0
        self._tick_task: asyncio.Task[Any] | None = None
        # Whether this gateway process itself runs inside a container. Decides
        # if Docker's internal DNS is usable for reaching HTTP MCPs; cached
        # because the answer cannot change without a restart.
        self._in_container: bool | None = None
        # Host path of the trusted-CA bundle to mount into containers (None =
        # no custom CAs configured). Set at startup and on CA CRUD; see
        # ca_bundle.refresh_ca_bundle.
        self.ca_bundle_path: str | None = None
        # MCP ids this replica currently leases, from the last tick (None =
        # not yet evaluated, e.g. before the first tick or in unit tests that
        # drive reconcile() directly). connected_handles() serves only owned
        # ids once known, closing the split-brain window where a stale local
        # handle keeps serving after another replica took the lease.
        self._owned_ids: set[int] | None = None
        self._started = False
        # Single tools/list_changed seam (T27b): fired whenever this
        # replica's lease-owned handle tool sets may have moved -- after
        # connect finalisation (initial connect and downstream refresh),
        # after disconnect, when a run ends unexpectedly, and at the end
        # of every reconcile (the tick tail: lease-loss and grant-only
        # visibility changes are only visible there). The gateway server
        # registers its per-session notifier here; the hook must stay
        # cheap (schedule, never await a client) and never raise.
        self._tools_changed_hook: Callable[[], Any] | None = None
        self._tools_refresh_locks: dict[int, asyncio.Lock] = {}
        # Same serialisation for primitives recapture (T30a), kept
        # separate so a tools refresh and a primitives refresh against
        # the same session never wait on each other's lock.
        self._primitives_refresh_locks: dict[int, asyncio.Lock] = {}
        # Resources serving seams (T30b): the gateway server registers a
        # resources-changed observer (per-session list_changed diffing,
        # fired alongside the tools hook) and a resource-updated observer
        # (downstream resource-updated fan-out). Both stay cheap/sync.
        self._resources_changed_hook: Callable[[], Any] | None = None
        self._prompts_changed_hook: Callable[[], Any] | None = None
        self._resource_updated_hook: Callable[[McpHandle, str], None] | None = None
        # Downstream resource subscriptions the agent edge currently wants,
        # per MCP id (original URIs). Owned by the gateway subscription
        # registry refcount transitions; applied to the live session
        # (legacy subscribe/unsubscribe, or the modern listen filter) and
        # re-applied after a reconnect. NOT cleared on disconnect: agent
        # subscriptions survive a downstream reconnect; restore replays it.
        self._downstream_resource_subscriptions: dict[int, set[str]] = {}
        # Modern-era downstream listen driver (one task per MCP): consumes
        # ResourcesListChanged / ResourceUpdated events off a listen stream.
        # Generations invalidate stale tasks after a filter rebuild.
        self._resource_listen_tasks: dict[int, asyncio.Task[None]] = {}
        self._resource_listen_generations: dict[int, int] = {}
        self._listen_factory: Callable[..., Any] = _modern_listen
        self._listen_reconnect_delay_seconds = 1.0

    @property
    def started(self) -> bool:
        """Whether :meth:`start` completed (used by the /readyz readiness probe)."""
        return self._started

    def _is_owned(self, mcp_id: int) -> bool:
        return self._owned_ids is None or mcp_id in self._owned_ids

    def set_tools_changed_hook(self, hook: Callable[[], Any] | None) -> None:
        """Register the tools/list_changed observer (see ``_tools_changed_hook``)."""
        self._tools_changed_hook = hook

    def set_resources_changed_hook(self, hook: Callable[[], Any] | None) -> None:
        """Register the resources/list_changed observer (T30b).

        Fired from the same manager seam as the tools hook (see
        ``_fire_tools_changed``): per-session diffing over each observer's
        own visible set silences no-ops, so fan-out costs one recompute.
        """
        self._resources_changed_hook = hook

    def set_prompts_changed_hook(self, hook: Callable[[], Any] | None) -> None:
        """Register the prompts/list_changed observer (T31).

        Fired from the same manager seams as the tools/resources hooks
        (see ``_fire_tools_changed`` / ``_finalize_connected_primitives``):
        per-session diffing over the visible prompt-name set silences
        no-ops, so fan-out costs one recompute per registered session.
        """
        self._prompts_changed_hook = hook

    def set_resource_updated_hook(self, hook: Callable[[McpHandle, str], None] | None) -> None:
        """Register the downstream resource-updated observer (T30b G5).

        Called synchronously with (owner handle, ORIGINAL uri) for every
        downstream resource update; the gateway namespaces and fans out
        to subscribed agent sessions only.
        """
        self._resource_updated_hook = hook

    def _invoke_hook(self, hook: Callable[[], Any] | None, label: str) -> None:
        """Invoke one change hook; never let it break the manager loop.

        Sync hooks run inline (the gateway's schedule coalesced checks and
        return at once); awaitable results are scheduled as tasks whose
        failures are logged, not raised.
        """
        if hook is None:
            return
        try:
            result = hook()
        except Exception:  # noqa: BLE001 - observer faults stay out of the loop
            logger.warning("%s hook raised; ignoring", label, exc_info=True)
            return
        if asyncio.iscoroutine(result):

            def _log_failure(task: asyncio.Task[Any]) -> None:
                if not task.cancelled() and task.exception() is not None:
                    logger.warning("%s hook task failed", label, exc_info=task.exception())

            asyncio.create_task(result).add_done_callback(_log_failure)

    def _fire_tools_changed(self) -> None:
        """Notify tools + resources + prompts observers (single seam).

        Every site that fires the tools hook (connect finalise, refresh,
        disconnect, reconcile tail) also fires the resources and prompts
        hooks (T30b/T31): grant- or lease-only visibility changes are only
        visible at those seams, and each notifier diffs its own visible
        set before sending.
        """
        self._invoke_hook(self._tools_changed_hook, "tools_changed")
        self._invoke_hook(self._resources_changed_hook, "resources_changed")
        self._invoke_hook(self._prompts_changed_hook, "prompts_changed")

    def _fire_resource_updated(self, handle: McpHandle, original_uri: str) -> None:
        """Notify the resource-updated observer; never raise into the tee."""
        hook = self._resource_updated_hook
        if hook is None:
            return
        try:
            hook(handle, original_uri)
        except Exception:  # noqa: BLE001 - fan-out faults stay out of the read loop
            logger.warning("resource_updated hook raised; ignoring", exc_info=True)

    def set_ca_bundle_path(self, path: str | None) -> None:
        """Point new container launches at the given host CA bundle (or none).

        Affects future launches only — running containers pick up changes on
        their next reconnect.
        """
        self.ca_bundle_path = path

    # -- launch spec resolution ------------------------------------------
    #
    # The catalog YAML is the single source of truth: every launch resolves the
    # container spec (image, command, env) and persistence (data_path) from the
    # catalog entry named by ``catalog_key``. The ``container_json`` /
    # ``persistent`` / ``data_path`` snapshot on the DB row is only a fallback
    # for MCPs whose catalog entry no longer exists, so stale snapshots self-
    # heal and catalog edits reach existing MCPs without manual re-saves.

    def _catalog_entry(self, mcp: Mcp) -> McpCatalogEntry | None:
        """Catalog entry via the single resolver (characterization seam)."""
        return launch.catalog_entry(mcp)

    def _catalog_config(self, mcp: Mcp) -> ContainerConfig | None:
        """Catalog-resolved spec, or ``None`` when the entry is gone (seam)."""
        if launch.catalog_entry(mcp) is None:
            return None
        return launch.resolve_launch_config(mcp)

    def _catalog_persistence(self, mcp: Mcp) -> tuple[bool, str | None]:
        """Persistence via the single resolver (characterization seam)."""
        return launch.resolve_persistence(mcp)

    def _desired_key(self, mcp: Mcp) -> str:
        """SHA-256 of the canonical desired-state string for one MCP.

        The canonical string embeds the resolved launch config, whose env
        values include decrypted secrets. Only its digest is stored on the
        handle (``repr=False`` there too), so a secret value can never surface
        through the handle's repr/debugger paths. Comparison semantics are
        unchanged: equal keys mean equal desired state.
        """
        cfg = launch.resolve_launch_config(mcp)
        cfg_json = json.dumps(cfg.model_dump(), sort_keys=True, default=str)
        persistent, data_path = launch.resolve_persistence(mcp)
        # The workspace slug (not its display name) is part of the tool
        # namespace and container name and is immutable on rename. MCP renames
        # still change identity, so they go through the reconnect/reconcile path.
        ws_slug = mcp.workspace.slug if mcp.workspace else ""
        canonical = (
            f"{mcp.transport}|{mcp.workspace_id}|{ws_slug}|{mcp.name}|"
            f"{persistent}|{data_path}|{cfg_json}"
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def _names(self, mcp: Mcp) -> tuple[str, str, str, str]:
        """Return ``(ws_slug, mcp_slug, container_name, volume_name)``."""
        slug = mcp_slug(mcp.name)
        ws_slug = mcp.workspace.slug if mcp.workspace else ""
        return ws_slug, slug, container_name(ws_slug, slug), data_volume_name(ws_slug, slug)

    # -- reconciliation ---------------------------------------------------

    async def reconcile(self, mcps: list[Mcp], *, owned_ids: set[int] | None = None) -> None:
        """Diff desired DB state against running handles.

        ``owned_ids`` limits actions to MCPs leased by this replica. Handles for
        non-owned MCPs are left untouched: losing a lease must never tear down a
        container that another replica is about to adopt.
        """
        if owned_ids is not None:
            self._owned_ids = set(owned_ids)
        async with self._lock:
            rows = {m.id: m for m in mcps}
            desired = {mid: m for mid, m in rows.items() if m.enabled}
            # Disabled MCPs with a local handle still need a lease so their
            # teardown is owned by exactly one replica.
            manageable = set(desired) | (set(self._handles) & set(rows))
            owned = manageable if owned_ids is None else set(owned_ids) & manageable

            for mid, handle in list(self._handles.items()):
                mcp = rows.get(mid)
                if not handle.volume_name:
                    _, _, _, handle.volume_name = self._names(handle.mcp)
                if mcp is None:
                    # The row is gone: delete_mcp() has already tried to drop
                    # the volume, possibly from a non-owning replica while this
                    # container was still running. Stop the container and drop
                    # the volume here too so it cannot be orphaned.
                    await self._disconnect(handle, status="stopped", drop_volume=True)
                    self._handles.pop(mid, None)
                    continue
                if mid not in owned:
                    # Another replica owns this MCP right now; do not mutate it.
                    continue
                if not mcp.enabled:
                    # Disabling is reversible. Stop the runtime, keep the data.
                    await self._disconnect(handle, status="stopped")
                    self._handles.pop(mid, None)
                    continue
                desired_key = self._desired_key(mcp)
                if handle.desired_key != desired_key:
                    await self._disconnect(handle, status="failed")
                    # Adopt the new desired state and retry promptly instead
                    # of parking a config-changed handle in "failed" with no
                    # reconnect deadline.
                    # Keep the original volume name and workspace namespace;
                    # only the MCP slug and container name follow an MCP rename.
                    ws_slug, slug, cname, _ = self._names(mcp)
                    handle.mcp = mcp
                    handle.desired_key = desired_key
                    handle.ws_slug = ws_slug
                    handle.slug = slug
                    handle.container_name = cname
                    handle.reconnect_at = 0.0

            for mcp in desired.values():
                if mcp.id not in owned:
                    continue
                existing_handle = self._handles.get(mcp.id)
                if existing_handle is None:
                    ws_slug, slug, cname, volume = self._names(mcp)
                    new_handle = McpHandle(
                        mcp=mcp,
                        slug=slug,
                        ws_slug=ws_slug,
                        desired_key=self._desired_key(mcp),
                        container_name=cname,
                        volume_name=volume,
                    )
                    self._handles[mcp.id] = new_handle
                    await self._connect(new_handle)
                elif (
                    existing_handle.status == "failed"
                    and existing_handle.reconnect_at is not None
                    and time.time() >= existing_handle.reconnect_at
                ):
                    await self._connect(existing_handle)
        # End-of-reconcile seam (T27b fix 1): tick() always ends by
        # calling reconcile(), so this fires exactly once per tick,
        # unconditionally. It is the only firing point that sees
        # lease-loss (owned_ids shrank: the non-owned handle above is
        # deliberately left untouched, so neither _disconnect nor
        # _finalize runs) -- and, via the per-session diff, grant-only
        # visibility changes land here too, at most one tick interval
        # later. Cost: one coalesced visibility recompute per
        # registered session per tick; unchanged sets stay silent.
        self._fire_tools_changed()

    async def tick(self) -> None:
        """Reconcile on a timer; reconnects failed MCPs with backoff."""
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from mcp_gateway.db.session import session_factory

        if session_factory is None:
            raise RuntimeError("session_factory is not configured")
        async with session_factory() as db:
            result = await db.execute(select(Mcp).options(selectinload(Mcp.workspace)))
            mcps = list(result.scalars().all())

        owned_ids: set[int] = set()
        # Include handles for disabled MCPs so their teardown is leased too.
        # Handles for deleted rows are excluded: lease acquisition would fail
        # the FK, and one such id would abort the whole batch UPSERT below.
        # Reconcile still stops those containers without dropping data.
        row_ids = {m.id for m in mcps}
        lease_ids = {m.id for m in mcps if m.enabled} | (set(self._handles) & row_ids)
        try:
            owned_ids = await leases.acquire_many(session_factory, lease_ids, REPLICA_ID)
        except Exception:  # noqa: BLE001 - fail closed for every MCP this tick
            logger.warning("Could not renew runtime leases (batch)", exc_info=True)
        self._owned_ids = set(owned_ids)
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

        from mcp_gateway.db.session import session_factory

        if session_factory is None:
            return
        try:
            active = await leases.active_mcp_ids(session_factory)
            async with session_factory() as db:
                result = await db.execute(select(Mcp).options(selectinload(Mcp.workspace)))
                rows = list(result.scalars().all())
            names = {h.container_name for h in self._handles.values() if h.container_name}
            names.update(self._names(m)[2] for m in rows if m.id in active)
        except Exception:  # noqa: BLE001 - startup must not fail on cleanup
            logger.warning("Skipping MCP container sweep", exc_info=True)
            return
        await self.sweep_containers(names)

    async def sweep_containers(self, keep: set[str]) -> None:
        """Remove stale gateway containers not present in ``keep``."""
        try:
            prefixed = await self.runtime.list_containers("mcp-gw-")
        except Exception:  # noqa: BLE001 - cleanup is best-effort
            logger.warning("Could not list MCP containers for sweep", exc_info=True)
            return
        for name in prefixed:
            if name.startswith("mcp-gw-") and name not in keep:
                try:
                    await self.runtime.remove(name)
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
        self._owned_ids = set()
        if self._tick_task is not None:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError, Exception:  # noqa: BLE001 - shutdown must not fail here
                pass
        from mcp_gateway.db.session import session_factory

        # Fail closed: if leases cannot be read, leave runtimes alone rather
        # than risk tearing down a container another replica now owns.
        owned: set[int] = set()
        if session_factory is not None:
            try:
                owned = await leases.owned_now(session_factory, list(self._handles), REPLICA_ID)
            except Exception:  # noqa: BLE001 - shutdown lease release is best-effort
                logger.warning("Could not confirm MCP runtime leases on shutdown", exc_info=True)

        async with self._lock:
            for mid, handle in list(self._handles.items()):
                if mid in owned:
                    await self._disconnect(handle, status="stopped")

        if session_factory is not None:
            try:
                await leases.release_all(session_factory, REPLICA_ID)
            except Exception:  # noqa: BLE001 - shutdown must stay best-effort
                logger.warning("Could not release MCP runtime leases", exc_info=True)
        set_owned_leases(REPLICA_ID, 0)

    # -- connection management -------------------------------------------

    async def _connect(self, handle: McpHandle) -> None:
        if handle._task and not handle._task.done():
            return
        handle._stop = asyncio.Event()
        handle.status = "connecting"
        handle.error = None
        handle.reconnect_at = None
        handle._task = asyncio.create_task(self._run(handle))

    async def _disconnect(
        self, handle: McpHandle, status: str = "stopped", drop_volume: bool = False
    ) -> None:
        handle._stop.set()
        if handle._task:
            handle._task.cancel()
            try:
                await handle._task
            except asyncio.CancelledError, Exception:  # noqa: BLE001 - shutdown must not fail here
                pass
            handle._task = None

        handle.session = None
        handle.status = status
        if handle.container_name:
            try:
                await self.runtime.remove(handle.container_name)
            except Exception:  # noqa: BLE001  (best-effort cleanup)
                logger.debug("container cleanup skipped for %s", handle.container_name)
        if drop_volume and handle.volume_name:
            try:
                await self.runtime.remove_volume(handle.volume_name)
            except Exception:  # noqa: BLE001  (best-effort cleanup)
                logger.debug("volume cleanup skipped for %s", handle.volume_name)
        # The handle left (or is leaving) the serving set: its tools are
        # no longer visible to any session on this replica.
        self._fire_tools_changed()

    async def disconnect(self, handle: McpHandle) -> None:
        async with self._lock:
            await self._disconnect(handle, status="stopped")

    async def reconnect(self, mcp: Mcp) -> McpHandle:
        """Force a reconnect of an MCP regardless of its current status.

        Replaces any existing handle (tearing down the old container/session)
        and immediately starts a fresh connection attempt. Unlike ``reconcile``
        this also works for handles parked in ``stopped``.
        """
        from mcp_gateway.db.session import session_factory

        if session_factory is not None and not await leases.try_acquire(
            session_factory, mcp.id, REPLICA_ID
        ):
            raise RuntimeError("MCP is owned by another gateway replica; retry shortly")

        async with self._lock:
            previous = self._handles.get(mcp.id)
            if previous is not None:
                await self._disconnect(previous, status="stopped")
            ws_slug, slug, cname, volume = self._names(mcp)
            handle = McpHandle(
                mcp=mcp,
                slug=slug,
                ws_slug=ws_slug,
                desired_key=self._desired_key(mcp),
                container_name=cname,
                # An explicit reconnect of a renamed MCP still uses its data.
                volume_name=previous.volume_name if previous is not None else volume,
                # Carry the rug-pull baseline across the forced reconnect so
                # a definition change landing exactly here still fires.
                tool_definition_hashes=(
                    previous.tool_definition_hashes if previous is not None else None
                ),
            )
            self._handles[mcp.id] = handle
            await self._connect(handle)
            return handle

    async def delete_runtime(self, mcp: Mcp) -> None:
        """Tear down an MCP's runtime and data volume before its row is deleted.

        Deletion is an explicit admin action. The lease is only used to decide
        whether this replica may tear down a local container; volume cleanup
        must happen even from a non-owning replica because the row is about to
        disappear. If the owner still has the container running, its reconcile
        of the missing row drops the volume after stopping that container.
        """
        factory = db_session.session_factory
        if factory is not None and not await leases.try_acquire(factory, mcp.id, REPLICA_ID):
            logger.warning(
                "delete_runtime: MCP %s owned by another replica; dropping volume anyway",
                mcp.id,
            )

        async with self._lock:
            handle = self._handles.pop(mcp.id, None)
            if handle is not None:
                await self._disconnect(handle, status="stopped")
                # Prefer the name captured at launch: a rename keeps the old
                # volume mounted, so the derived name may no longer match.
                volume_name = handle.volume_name or self._names(mcp)[3]
            else:
                volume_name = self._names(mcp)[3]

        # Persistence is catalog-authoritative; the DB snapshot may be stale.
        persistent, _ = launch.resolve_persistence(mcp)
        if persistent and volume_name:
            try:
                await self.runtime.remove_volume(volume_name)
                logger.info("Dropped persistent volume %s for deleted MCP %s", volume_name, mcp.id)
            except Exception:  # noqa: BLE001  (best-effort cleanup)
                logger.debug("Volume cleanup skipped for %s", volume_name)

    def _container_config(self, mcp: Mcp) -> ContainerConfig:
        """Snapshot fallback for a gone catalog entry (seam)."""
        return launch.snapshot_launch_config(mcp)

    def _with_ca_trust(self, cfg: ContainerConfig) -> ContainerConfig:
        """Mount the trusted-CA bundle and set the standard trust env vars.

        No-op when no bundle is configured (or the file is gone). Trust env
        vars are only applied for keys the catalog/user did not set explicitly.
        """
        # Fall back to the settings-derived bundle path in volume mode: some
        # manager instances never had set_ca_bundle_path() called (e.g. the
        # MCP app's own manager), and their launches would silently miss CA
        # trust injection while later reconnects on the primary manager work.
        # Scoped to volume mode so an unconfigured deployment never injects a
        # stray temp-dir bundle.
        path = self.ca_bundle_path
        if not path and settings.ca_bundle_volume:
            path = str(default_bundle_path())
        if not path or not Path(path).is_file():
            return cfg
        updates: dict[str, Any] = {}
        volume = settings.ca_bundle_volume
        if volume:
            # Gateway runs containerized: bind-mount sources are resolved on
            # the host, so share the bundle via a named volume instead — it is
            # mounted at /etc/mcp-gateway in both the gateway and MCP containers.
            if not any(v.name == volume for v in cfg.volumes):
                updates["volumes"] = [
                    *cfg.volumes,
                    ContainerVolume(name=volume, container=CONTAINER_CA_DIR, ro=True),
                ]
        elif not any(m.container == CONTAINER_CA_PATH for m in cfg.mounts):
            updates["mounts"] = [
                *cfg.mounts,
                ContainerMount(host=path, container=CONTAINER_CA_PATH, ro=True),
            ]
        env = {**ca_env_vars(), **cfg.env}
        if env != cfg.env:
            updates["env"] = env
        if not updates:
            return cfg
        logger.debug("Injecting CA trust bundle %s into %s", path, cfg.image_ref())
        return cfg.model_copy(update=updates)

    def _with_egress_proxy(self, cfg: ContainerConfig) -> ContainerConfig:
        """Force egress-proxy env vars onto proxied-tier launches (T24b).

        The proxied network is internal (no NAT), so the allowlisting
        egress-proxy service is the container's only outbound path. Unlike
        CA-trust injection above (where explicit catalog/user values win),
        operator-set proxy vars on this tier are overridden with a warning
        (see apply_egress_proxy_env): honoring a different proxy would
        bypass the allowlist, and honoring none would strand the MCP.
        Applied here, in the launch path shared by catalog-resolved and
        snapshot-fallback specs, so the injected vars ride the same
        env-file/argv delivery (runtime ``_env_argv``) as all other env.
        """
        return apply_egress_proxy_env(cfg)

    def _launch_config(
        self,
        mcp: Mcp,
        ws_slug: str = "",
        volume_name: str | None = None,
        *,
        include_persistent: bool = True,
    ) -> ContainerConfig:
        """Resolve the launch spec, appending the persistent data volume.

        The catalog entry named by ``mcp.catalog_key`` is authoritative: image,
        command, env, and persistence (``data_path``) are re-resolved from the
        YAML on every launch so catalog edits reach existing MCPs and stale DB
        snapshots self-heal. ``container_json`` is only used when the catalog
        entry no longer exists.
        """
        cfg = launch.resolve_launch_config(mcp)
        cfg = self._with_ca_trust(cfg)
        cfg = self._with_egress_proxy(cfg)
        persistent, data_path = launch.resolve_persistence(mcp)
        if not include_persistent or not persistent or not data_path:
            return cfg
        if not ws_slug:
            ws_slug = mcp.workspace.slug if mcp.workspace else ""
        vol = ContainerVolume(
            name=volume_name or data_volume_name(ws_slug, mcp_slug(mcp.name)),
            container=data_path,
        )
        if any(v.name == vol.name for v in cfg.volumes):
            return cfg
        return cfg.model_copy(update={"volumes": [*cfg.volumes, vol]})

    # -- transports -------------------------------------------------------
    #
    # ``Mcp.transport`` (part of the desired-state key, so changing it
    # forces a reconnect) resolves through ``TRANSPORT_ADAPTERS`` in
    # ``mcps/runtime/registry.py``: no transport branch lives here. Each
    # adapter wraps its connection class in ``mcps/connection.py`` (stdio
    # is the default; http's adapter rejects a spec with no HTTP target).

    def _validate_transport(self, mcp: Mcp, cfg: ContainerConfig) -> None:
        """Fail fast on an unregistered transport, listing registered names."""
        del cfg  # transport-specific targets are validated by the adapter factory
        resolve_transport_adapter(mcp.transport)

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
    ) -> McpConnection:
        """Create the connection for ``Mcp.transport`` via the adapter spec.

        ``tools_list_changed_handler`` (run-path only) is attached after
        construction so transport adapter factories keep their existing
        signatures; the connection template turns downstream
        ``notifications/tools/list_changed`` messages into invocations.
        """
        factory = resolve_transport_adapter(mcp.transport)
        conn = factory(
            self.runtime,
            cfg,
            name,
            ws_slug,
            ca_bundle_path=self.ca_bundle_path,
            skip_preflight=True,
            address_mode=self._http_address_mode(),
            in_container=self._runs_in_container(),
        )
        if tools_list_changed_handler is not None:
            conn.tools_list_changed_handler = tools_list_changed_handler
        if resources_list_changed_handler is not None:
            conn.resources_list_changed_handler = resources_list_changed_handler
        if prompts_list_changed_handler is not None:
            conn.prompts_list_changed_handler = prompts_list_changed_handler
        if resource_updated_handler is not None:
            conn.resource_updated_handler = resource_updated_handler
        return conn

    def _schedule_tools_refresh(self, handle: McpHandle) -> None:
        """Queue a downstream tools refresh without blocking the read loop."""

        def _log_failure(task: asyncio.Task[bool]) -> None:
            if not task.cancelled() and task.exception() is not None:
                logger.warning(
                    "downstream tools refresh failed for mcp %s",
                    handle.mcp.name,
                    exc_info=task.exception(),
                )

        asyncio.create_task(self._refresh_handle_tools(handle)).add_done_callback(_log_failure)

    async def _refresh_handle_tools(self, handle: McpHandle) -> bool:
        """Re-list a connected downstream's tools after its list_changed.

        Rides the exact connect-time finalisation path (invalid-name
        filtering, catalog annotations, definition tripwire) so a refresh
        is indistinguishable from a reconnect that kept the session. A
        dead session simply fails the refresh -- the watchdog/reconnect
        machinery owns recovery. Serialised per MCP so a burst of
        downstream notifications collapses into sequential re-lists
        against the same session.
        """
        session = handle.session
        if session is None or handle.status != "connected":
            return False
        lock = self._tools_refresh_locks.setdefault(handle.mcp.id, asyncio.Lock())
        async with lock:
            if handle.session is not session or handle.status != "connected":
                # Reconnected (or dropped) while waiting: the new connect's
                # finalisation carries the fresh list.
                return False
            try:
                listed = await session.list_tools()
            except Exception:  # noqa: BLE001 - refresh failure must not kill the loop
                logger.warning(
                    "downstream tools refresh failed for mcp %s",
                    handle.mcp.name,
                    exc_info=True,
                )
                return False
            if handle.era == "modern":
                handle.list_ttl_ms = getattr(listed, "ttl_ms", None)
                handle.list_cache_scope = getattr(listed, "cache_scope", None)
            entry = self._catalog_entry(handle.mcp)
            await self._finalize_connected_tools(
                handle,
                list(listed.tools),
                entry.tool_annotations if entry else {},
            )
            return True

    def _schedule_primitives_refresh(self, handle: McpHandle) -> None:
        """Queue a downstream primitives recapture without blocking the read loop."""

        def _log_failure(task: asyncio.Task[bool]) -> None:
            if not task.cancelled() and task.exception() is not None:
                logger.warning(
                    "downstream primitives refresh failed for mcp %s",
                    handle.mcp.name,
                    exc_info=task.exception(),
                )

        asyncio.create_task(self._refresh_handle_primitives(handle)).add_done_callback(_log_failure)

    async def _refresh_handle_primitives(self, handle: McpHandle) -> bool:
        """Recapture resources/templates/prompts after downstream list_changed.

        Rides the capture + finalize path used at connect, so a refresh
        is indistinguishable from a reconnect that kept the session.
        Capture failures degrade per primitive inside the finalize (the
        handle keeps a recorded reason); only a dead/absent session
        fails the refresh itself, exactly like the tools refresh -- the
        watchdog/reconnect machinery owns recovery. Serialised per MCP
        under its own lock.
        """
        session = handle.session
        if session is None or handle.status != "connected":
            return False
        lock = self._primitives_refresh_locks.setdefault(handle.mcp.id, asyncio.Lock())
        async with lock:
            if handle.session is not session or handle.status != "connected":
                return False
            capture = await capture_primitives(session)
            self._finalize_connected_primitives(handle, capture)
            return True

    def _http_address_mode(self) -> str:
        mode = (settings.mcp_http_address_mode or "auto").strip().lower()
        return mode if mode in ("auto", "network", "published") else "auto"

    def _runs_in_container(self) -> bool:
        """Whether this gateway process itself runs inside a container.

        A gateway on the host cannot resolve container names through Docker's
        internal DNS, so it must dial the published loopback port instead.
        """
        if self._in_container is None:
            self._in_container = runs_in_container()
        return self._in_container

    async def resolve_endpoint(self, cfg: ContainerConfig, name: str) -> str:
        """Resolve the Streamable HTTP URL the gateway dials for a container."""
        return await resolve_http_endpoint(
            self.runtime,
            cfg,
            name,
            address_mode=self._http_address_mode(),
            in_container=self._runs_in_container(),
        )

    # -- manager-owned runtime access -------------------------------------
    # Routers call these methods instead of reaching into ``manager.runtime``,
    # so runtime adapter types stay inside the mcps package.

    async def pull_image(self, mcp: Mcp) -> str:
        """Ensure the MCP's image is present, forcing a registry pull.

        Resolves the launch spec through the single resolver, forces
        ``pull_policy="always"`` (an explicit admin pull must re-check the
        registry instead of trusting a local cache), and translates adapter
        errors into domain errors. Returns the image reference.
        """
        cfg = launch.resolve_launch_config(mcp).model_copy(update={"pull_policy": "always"})
        try:
            await self.runtime.ensure_image(cfg)
        except ImageNotAvailable as exc:
            raise McpImageUnavailable(cfg.image_ref()) from exc
        except ImagePullFailed as exc:
            raise McpImagePullFailed(cfg.image_ref()) from exc
        return cfg.image_ref()

    async def container_logs(self, mcp_id: int, tail: int = 200) -> str:
        """Recent container logs for an MCP, or ``""`` when nothing is running.

        ``tail`` is clamped to the runtime's accepted 1..5000 window. Runtime
        timeouts keep propagating unchanged (the router does not map them).
        """
        handle = self.handle(mcp_id)
        if handle is None or not handle.container_name:
            return ""
        tail = max(1, min(tail, 5000))
        return await self.runtime.logs(handle.container_name, tail=tail)

    async def _run(self, handle: McpHandle) -> None:
        m = handle.mcp
        cfg: ContainerConfig | None = None
        handle.attempt_id = str(time.time_ns())
        handle.started_at = time.time()
        handle.finished_at = None
        handle.container_status = None
        try:
            cfg = self._launch_config(m, handle.ws_slug, handle.volume_name)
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
        runtime_diag = await self.runtime.preflight(cfg)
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
            self._validate_transport(m, cfg)
            handle.phase = "run"

            conn = self._create_connection(
                m,
                cfg,
                handle.container_name,
                handle.ws_slug,
                tools_list_changed_handler=lambda: self._schedule_tools_refresh(handle),
                resources_list_changed_handler=lambda: self._schedule_primitives_refresh(handle),
                prompts_list_changed_handler=lambda: self._schedule_primitives_refresh(handle),
                resource_updated_handler=lambda uri: self._fire_resource_updated(handle, uri),
            )
            async with conn.connect() as result:
                handle.session = result.session
                handle.era = result.era
                handle.protocol_version = result.protocol_version
                handle.list_ttl_ms = result.list_ttl_ms
                handle.list_cache_scope = result.list_cache_scope

                entry = self._catalog_entry(m)
                await self._finalize_connected_tools(
                    handle,
                    result.tools,
                    entry.tool_annotations if entry else {},
                )
                self._finalize_connected_primitives(handle, result.primitives)

                handle.status = "connected"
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
                await self._restore_downstream_resource_subscriptions(handle)
                await self._start_resource_listen(handle)

                await self._record_event(
                    mcp_id=m.id,
                    operation="connect",
                    diagnostic=result.diagnostic,
                    started_at=handle.started_at,
                    finished_at=handle.finished_at,
                    tool_count=len(handle.tools),
                )
                logger.info("mcp %s connected (%d tools)", m.name, len(handle.tools))

                # Race a deliberate disconnect (_stop) against the transport
                # watchdog: the SDK's stdio_client does not signal when the
                # downstream process dies, so without this a crashed MCP would
                # hang in "connected" forever.
                stop_task = asyncio.create_task(handle._stop.wait())
                watch_task = asyncio.create_task(self._watch_connection(handle, handle.session))
                try:
                    await asyncio.wait(
                        {stop_task, watch_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for task in (stop_task, watch_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(stop_task, watch_task, return_exceptions=True)
                    # The session is ending: stop consuming its listen
                    # stream. The desired-subscription set survives for
                    # the reconnect restore (see __init__).
                    self._stop_resource_listen(handle)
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
                code = _PHASE_FAILURE_CODES.get(handle.phase, "run_failed")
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
            await self._stop_and_join_resource_listen(handle)
            handle.session = None
            if handle.status not in ("failed", "stopped"):
                if handle._stop.is_set():
                    handle.status = "stopped"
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
                    self._mark_failed(handle, diagnostic)
                    await self._record_event(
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
            self._fire_tools_changed()

    # -- connect-time tool finalisation -------------------------------------
    #
    # Everything downstream-declared passes through here exactly once per
    # connect, before the tools become visible: names that cannot be
    # namespaced safely are dropped (per-tool, fail-closed), catalog
    # annotation overrides are applied (with a loud tripwire when one flips
    # an explicit downstream False to True), and the resulting definitions
    # are hashed against the previous connect's hashes (rug-pull tripwire).
    # Tripwire events ride the existing mcp_connection_events table (the
    # admin-visible lifecycle feed) rather than the ClickHouse audit log:
    # same operators see them. The operations are still registered in
    # audit.schema DATASETS (manager-internal section, like connect/test)
    # because the architecture audit checks treat every operation= call
    # site as auditable regardless of sink.

    async def _finalize_connected_tools(
        self,
        handle: McpHandle,
        tools: list[Tool],
        catalog_annotations: dict[str, dict[str, bool]],
    ) -> None:
        valid = self._filter_invalid_tool_names(
            ws_slug=handle.ws_slug,
            slug=handle.slug,
            mcp_id=handle.mcp.id,
            mcp_name=handle.mcp.name,
            tools=tools,
        )
        flips = self._apply_catalog_annotations(handle, valid, catalog_annotations)
        handle.tools = valid
        await self._record_annotation_flips(handle, flips)
        await self._detect_tool_definition_changes(handle)
        # The handle's visible tool set just settled (initial connect or
        # downstream refresh): let per-session diffing see it.
        self._fire_tools_changed()

    def _finalize_connected_primitives(self, handle: McpHandle, capture: PrimitivesCapture) -> None:
        """Store a primitives capture on the handle (connect + refresh).

        Mirrors ``_finalize_connected_tools`` filtering discipline:
        fail-closed per item (schemeless resource URIs/templates and
        empty prompt names are dropped with a warning; duplicates
        collapse to the first occurrence), plus definition-hash
        baselines for the T30b rug-pull tripwire. Fires the
        resources-changed hook (T30b): the gateway per-session
        resources/list_changed notifier diffs each session visible URI
        set against this settled inventory.
        """
        handle.server_capabilities = capture.server_capabilities
        handle.resources = self._filter_namespaceable_resources(handle, capture.resources)
        handle.resource_templates = self._filter_namespaceable_templates(
            handle, capture.resource_templates
        )
        handle.prompts = self._filter_prompts(handle, capture.prompts)
        handle.primitives_capture_errors = dict(capture.errors)
        handle.resource_definition_hashes = {
            resource.uri: _definition_hash(resource) for resource in handle.resources
        }
        handle.prompt_definition_hashes = {
            prompt.name: _definition_hash(prompt) for prompt in handle.prompts
        }
        handle.resources_list_ttl_ms = capture.resources_ttl_ms
        handle.resources_list_cache_scope = capture.resources_cache_scope
        handle.resource_templates_list_ttl_ms = capture.resource_templates_ttl_ms
        handle.resource_templates_list_cache_scope = capture.resource_templates_cache_scope
        # The handle visible resource/prompt sets just settled (initial
        # connect or downstream refresh): let per-session diffing see them.
        self._invoke_hook(self._resources_changed_hook, "resources_changed")
        self._invoke_hook(self._prompts_changed_hook, "prompts_changed")

    def _filter_namespaceable_resources(
        self, handle: McpHandle, resources: list[Resource]
    ) -> list[Resource]:
        """Drop schemeless/duplicate resource URIs (fail-closed per item)."""
        valid: list[Resource] = []
        seen: set[str] = set()
        for resource in resources:
            if not is_namespaceable_uri(resource.uri):
                logger.warning(
                    "invalid_resource_uri_skipped",
                    extra={
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "resource_uri": resource.uri,
                        "reason": "resource URI has no parseable scheme: prefix",
                    },
                )
                continue
            if resource.uri in seen:
                continue
            seen.add(resource.uri)
            valid.append(resource)
        return valid

    def _filter_namespaceable_templates(
        self, handle: McpHandle, templates: list[ResourceTemplate]
    ) -> list[ResourceTemplate]:
        """Drop schemeless/duplicate template URIs (fail-closed per item)."""
        valid: list[ResourceTemplate] = []
        seen: set[str] = set()
        for template in templates:
            if not is_namespaceable_uri(template.uri_template):
                logger.warning(
                    "invalid_resource_template_skipped",
                    extra={
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "resource_uri_template": template.uri_template,
                        "reason": "resource template URI has no parseable scheme: prefix",
                    },
                )
                continue
            if template.uri_template in seen:
                continue
            seen.add(template.uri_template)
            valid.append(template)
        return valid

    def _filter_prompts(self, handle: McpHandle, prompts: list[Prompt]) -> list[Prompt]:
        """Drop empty/duplicate prompt names (fail-closed per item)."""
        valid: list[Prompt] = []
        seen: set[str] = set()
        for prompt in prompts:
            if not prompt.name:
                logger.warning(
                    "invalid_prompt_name_skipped",
                    extra={
                        "mcp_id": handle.mcp.id,
                        "mcp_name": handle.mcp.name,
                        "prompt_name": prompt.name,
                        "reason": "prompt name is empty",
                    },
                )
                continue
            if prompt.name in seen:
                continue
            seen.add(prompt.name)
            valid.append(prompt)
        return valid

    def _filter_invalid_tool_names(
        self,
        *,
        ws_slug: str,
        slug: str,
        mcp_id: int,
        mcp_name: str,
        tools: list[Tool],
    ) -> list[Tool]:
        """Drop tools whose names cannot be namespaced safely (fail-closed per tool)."""
        valid: list[Tool] = []
        for tool in tools:
            reason = _invalid_tool_name_reason(tool.name, ws_slug, slug)
            if reason is not None:
                logger.warning(
                    "invalid_tool_name_skipped",
                    extra={
                        "mcp_id": mcp_id,
                        "mcp_name": mcp_name,
                        "tool_name": tool.name,
                        "reason": reason,
                    },
                )
                continue
            valid.append(tool)
        return valid

    def _apply_catalog_annotations(
        self,
        handle: McpHandle,
        tools: list[Tool],
        catalog_annotations: dict[str, dict[str, bool]],
    ) -> list[tuple[str, str]]:
        """Overlay catalog annotations; return (tool, key) False->True flips."""
        flips: list[tuple[str, str]] = []
        if not catalog_annotations:
            return flips
        for tool in tools:
            ann = catalog_annotations.get(tool.name, catalog_annotations.get("default"))
            if not ann:
                continue
            if tool.annotations is None:
                tool.annotations = ToolAnnotations(**ann)  # type: ignore[arg-type]
            else:
                for key in false_to_true_flips(tool.annotations, ann):
                    flips.append((tool.name, key))
                    logger.warning(
                        "catalog_annotation_override_flip",
                        extra={
                            "mcp_id": handle.mcp.id,
                            "mcp_name": handle.mcp.name,
                            "tool_name": tool.name,
                            "annotation": key,
                        },
                    )
                apply_annotations(tool.annotations, ann)
        return flips

    async def _record_annotation_flips(
        self, handle: McpHandle, flips: list[tuple[str, str]]
    ) -> None:
        if not flips:
            return
        detail = ", ".join(f"{tool_name}: {key}" for tool_name, key in flips[:20])
        if len(flips) > 20:
            detail += f" (+{len(flips) - 20} more)"
        await self._record_security_event(
            handle,
            operation="annotation_override",
            code="catalog_annotation_flip",
            message=(
                "Catalog tool_annotations flipped explicit downstream False "
                f"to True at connect: {detail}"
            ),
        )

    async def _detect_tool_definition_changes(self, handle: McpHandle) -> None:
        """Compare this connect's tool hashes against the previous connect's.

        The previous hashes live on the handle (in-memory, per-process), so
        a definition change landing on reconnect — the classic rug-pull —
        fires exactly one admin-visible event; the first connect after a
        restart only establishes the baseline.
        """
        current = {tool.name: _tool_definition_hash(tool) for tool in handle.tools}
        previous = handle.tool_definition_hashes
        handle.tool_definition_hashes = current
        if previous is None:
            return
        added = sorted(set(current) - set(previous))
        removed = sorted(set(previous) - set(current))
        changed = sorted(
            name for name in current if name in previous and current[name] != previous[name]
        )
        if not (added or removed or changed):
            return

        def _fmt(names: list[str]) -> str:
            shown = ", ".join(names[:20])
            if len(names) > 20:
                shown += f" (+{len(names) - 20} more)"
            return shown or "-"

        logger.warning(
            "mcp_tool_definitions_changed",
            extra={
                "mcp_id": handle.mcp.id,
                "mcp_name": handle.mcp.name,
                "added_tools": added,
                "removed_tools": removed,
                "changed_tools": changed,
            },
        )
        await self._record_security_event(
            handle,
            operation="tool_definitions_changed",
            code="tool_definitions_changed",
            message=(
                "Tool definitions changed since previous connect: "
                f"added=[{_fmt(added)}] removed=[{_fmt(removed)}] "
                f"changed=[{_fmt(changed)}]"
            ),
        )

    async def _record_security_event(
        self, handle: McpHandle, *, operation: str, code: str, message: str
    ) -> None:
        """Record a tripwire event; never let the write fail the connect."""
        diagnostic = McpDiagnostic(code=code, message=message, phase="list_tools", status="error")
        try:
            await self._record_event(
                mcp_id=handle.mcp.id,
                operation=operation,
                diagnostic=diagnostic,
                started_at=handle.started_at,
                finished_at=handle.finished_at,
                tool_count=len(handle.tools),
            )
        except Exception:  # noqa: BLE001 - tripwire must not break connectivity
            logger.warning(
                "failed to record %s event for mcp %s",
                operation,
                handle.mcp.name,
                exc_info=True,
            )

    async def _watch_connection(self, handle: McpHandle, session: ClientSession) -> None:
        """Return when the downstream connection is lost.

        Periodically probes the MCP: a legacy-era ping (the spec-2026-07-28
        modern era removed ``ping``, so a modern handle is re-probed with
        ``server/discover`` at its negotiated version instead — bounded by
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
                    status = await self.runtime.inspect(handle.container_name)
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

    def _mark_failed(self, handle: McpHandle, diagnostic: McpDiagnostic) -> None:
        """Apply the failure-state mutations shared by every failed attempt."""
        handle.status = "failed"
        handle.phase = diagnostic.phase
        handle.error = diagnostic.message
        handle.diagnostic_code = diagnostic.code
        handle.diagnostic_message = diagnostic.message
        handle.finished_at = time.time()
        handle.attempts += 1
        # Capped exponential backoff with jitter; the old fixed 5s delay
        # hammered a persistently broken MCP every tick.
        delay = min(60.0, 5.0 * (2 ** min(handle.attempts - 1, 5)))
        handle.reconnect_at = time.time() + delay + random.uniform(0, 1)

    async def _fail_attempt(
        self,
        handle: McpHandle,
        diagnostic: McpDiagnostic,
        operation: str,
        started_at: float | None,
    ) -> None:
        self._mark_failed(handle, diagnostic)
        set_mcp_status(handle.ws_slug, handle.slug, -1)
        record_mcp_connection_event(handle.ws_slug, handle.slug, operation, "error")
        await self._record_event(
            mcp_id=handle.mcp.id,
            operation=operation,
            diagnostic=diagnostic,
            started_at=started_at,
            finished_at=handle.finished_at,
            retry_at=handle.reconnect_at,
        )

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
    ) -> None:
        if db_session.session_factory is None:
            return
        duration_ms = None
        if started_at is not None and finished_at is not None:
            duration_ms = max(0, int((finished_at - started_at) * 1000))

        async def _write_event(db: Any) -> None:
            db.add(
                McpConnectionEvent(
                    mcp_id=mcp_id,
                    operation=operation,
                    status=diagnostic.status,
                    phase=diagnostic.phase,
                    code=diagnostic.code,
                    message=diagnostic.message,
                    duration_ms=duration_ms,
                    tool_count=tool_count,
                    retry_at=datetime.fromtimestamp(retry_at) if retry_at else None,
                )
            )
            await db.commit()

        await run_with_fresh_session(
            db_session.session_factory,
            _write_event,
            operation_name="record MCP connection event",
        )

    # -- catalog + routing ------------------------------------------------

    def connected_handles(self) -> list[McpHandle]:
        """Connected handles this replica may serve (lease-gated).

        A handle whose lease moved to another replica must stop being
        advertised/served here even if its local session is still up; the
        transport layer additionally 503s ``owner_changed`` for requests
        routed to a non-owner. Before the first tick (ownership unknown)
        handles are served as before.
        """
        return [h for mid, h in self._handles.items() if h.connected and self._is_owned(mid)]

    def handle_by_namespace(self, ws_slug: str, mcp_slug_: str) -> McpHandle | None:
        for handle in self._handles.values():
            if handle.ws_slug == ws_slug and handle.slug == mcp_slug_:
                return handle
        return None

    def handle(self, mcp_id: int) -> McpHandle | None:
        return self._handles.get(mcp_id)

    def capture_tool_map(self, mcp_id: int) -> tuple[dict[str, str] | None, str | None]:
        """Current tool name -> class map for one MCP (T25b re-check seam).

        Reads only this replica's running handles: the connected handle's
        finalized tool list (names after connect-time filtering, classes
        via T17 ``classify_tool_class`` on the catalog-annotation-overlaid
        tools). Lease-gated exactly like ``connected_handles``: a handle
        this replica no longer owns may be a stale session from before
        the lease moved (reconcile leaves non-owned handles untouched),
        so it is reported unavailable instead of being read as current.
        A missing or not-yet-connected handle likewise returns an
        unavailable reason -- never a fabricated empty map. The handle's
        tools are replaced only inside ``_finalize_connected_tools``
        before the status flips to connected, so a connected read here is
        always a settled post-connect list.
        """
        if not self._is_owned(mcp_id):
            return None, "owned by another replica (lease held elsewhere)"
        handle = self._handles.get(mcp_id)
        if handle is None:
            return None, (
                "no running handle on this replica "
                "(MCP not launched here or owned by another replica)"
            )
        if not handle.connected:
            detail = handle.error or handle.diagnostic_message or handle.status
            return None, f"handle not connected (status={handle.status}: {detail})"
        return {tool.name: classify_tool_class(tool) for tool in handle.tools}, None

    def status_all(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for handle in self._handles.values():
            out.append(
                {
                    "id": handle.mcp.id,
                    "name": handle.mcp.name,
                    "workspace_id": handle.mcp.workspace_id,
                    "status": handle.status,
                    "error": handle.error,
                    "era": handle.era,
                    "protocol_version": handle.protocol_version,
                    "phase": handle.phase,
                    "diagnostic_code": handle.diagnostic_code,
                    "tools": len(handle.tools),
                    "last_seen": handle.last_seen,
                    "container_status": handle.container_status,
                }
            )
        return out

    async def call_tool(
        self, handle: McpHandle, name: str, arguments: dict[str, Any]
    ) -> CallToolResult:
        if not handle.connected or handle.session is None:
            raise RuntimeError(f"mcp {handle.mcp.name} is not connected")
        return await handle.session.call_tool(name, arguments)

    async def read_resource(
        self, handle: McpHandle, uri: str
    ) -> ReadResourceResult | InputRequiredResult:
        """Downstream resources/read (T30b); MRTR surfaces, gateway maps it.

        Called with allow_input_required=True so an InputRequiredResult
        returns to the serving layer (which maps it to a coded error --
        the gateway has no sampling/elicitation callbacks to complete it)
        instead of raising the SDK RuntimeError.
        """
        if not handle.connected or handle.session is None:
            raise RuntimeError(f"mcp {handle.mcp.name} is not connected")
        return await handle.session.read_resource(uri, allow_input_required=True)

    async def get_prompt(
        self, handle: McpHandle, name: str, arguments: dict[str, str] | None
    ) -> GetPromptResult | InputRequiredResult:
        """Downstream prompts/get (T31); MRTR surfaces, gateway maps it.

        Called with allow_input_required=True so an InputRequiredResult
        returns to the serving layer (which maps it to a coded error --
        the gateway has no sampling/elicitation callbacks to complete it)
        instead of raising the SDK RuntimeError. ``arguments`` are the
        caller's prompt arguments, passed through verbatim.
        """
        if not handle.connected or handle.session is None:
            raise RuntimeError(f"mcp {handle.mcp.name} is not connected")
        return await handle.session.get_prompt(name, arguments, allow_input_required=True)

    async def downstream_subscribe_resource(self, handle: McpHandle, uri: str) -> None:
        """Subscribe the downstream session to one ORIGINAL uri (refcounted up).

        Called by the gateway registry only on the 0-to-1 transition for
        (owner, uri). Legacy era: the (deprecated but served) downstream
        subscribe call. Modern era: the uri joins the listen-driver filter
        and the stream is rebuilt, since the filter is per-stream. Raises on
        a dead session or a failed legacy subscribe -- the caller rolls its
        registry entry back. The desired set is updated first so a later
        reconnect restore replays the intent, and rolled back on failure so
        desired always equals live downstream subscriptions (fix round 1).
        """
        if not handle.connected or handle.session is None:
            raise RuntimeError(f"mcp {handle.mcp.name} is not connected")
        self._downstream_resource_subscriptions.setdefault(handle.mcp.id, set()).add(uri)
        if handle.era == "modern":
            await self._start_resource_listen(handle)
            return
        try:
            await handle.session.subscribe_resource(uri)
        except Exception:
            # Roll back the desired-set add (fix round 1): the desired set
            # must equal the live downstream subscriptions after a failure,
            # or the reconnect restore would replay a subscription no agent
            # holds and a retry would double-subscribe downstream.
            desired = self._downstream_resource_subscriptions.get(handle.mcp.id)
            if desired is not None:
                desired.discard(uri)
                if not desired:
                    self._downstream_resource_subscriptions.pop(handle.mcp.id, None)
            raise

    async def downstream_unsubscribe_resource(self, handle: McpHandle, uri: str) -> None:
        """Release one downstream subscription (refcount reached zero).

        Best-effort by design: the desired set is updated first, then the
        live session is told. A failure (dead session mid-teardown) is
        logged, never raised -- the agent-side unsubscribe has already
        succeeded, and the reconnect restore replays the CURRENT desired
        set, so a missed release cannot resurrect a dead subscription.
        """
        desired = self._downstream_resource_subscriptions.get(handle.mcp.id)
        if desired is not None:
            desired.discard(uri)
        if handle.era == "modern":
            await self._start_resource_listen(handle)
            return
        session = handle.session
        if session is None:
            return
        try:
            await session.unsubscribe_resource(uri)
        except Exception:  # noqa: BLE001 - release is best-effort, see docstring
            logger.warning(
                "downstream resource unsubscribe failed for mcp %s uri %s",
                handle.mcp.name,
                uri,
                exc_info=True,
            )

    async def _restore_downstream_resource_subscriptions(self, handle: McpHandle) -> None:
        """Replay desired downstream subscriptions onto a fresh session.

        Legacy era: one subscribe call per desired uri (best-effort per
        uri -- one refusing uri must not starve the others). Modern era is
        covered by the listen driver filter; nothing to replay here.
        """
        if handle.era == "modern":
            return
        session = handle.session
        if session is None:
            return
        for uri in sorted(self._downstream_resource_subscriptions.get(handle.mcp.id, set())):
            try:
                await session.subscribe_resource(uri)
            except Exception:  # noqa: BLE001 - per-uri restore is best-effort
                logger.warning(
                    "downstream resource re-subscribe failed for mcp %s uri %s",
                    handle.mcp.name,
                    uri,
                    exc_info=True,
                )

    async def _start_resource_listen(self, handle: McpHandle) -> None:
        """(Re)start the modern downstream listen driver for one handle.

        No-ops for legacy handles, missing sessions, and handles whose
        captured capabilities advertise neither resources nor prompts
        (T31 fix 1: prompts-only modern handles also get a stream, since
        their list changes otherwise never trigger a recapture). The
        per-stream filter requests each list_changed flag only when the
        corresponding capability is advertised. Restarting bumps
        the generation, cancels the old task, and AWAITS its exit before
        opening the new stream, so old/new listen streams never overlap
        (fix round 1).
        """
        if handle.era != "modern":
            return
        caps = getattr(handle, "server_capabilities", None)
        if caps is None or (
            getattr(caps, "resources", None) is None and getattr(caps, "prompts", None) is None
        ):
            return
        session = handle.session
        if session is None:
            return
        generation = self._resource_listen_generations.get(handle.mcp.id, 0) + 1
        self._resource_listen_generations[handle.mcp.id] = generation
        old = self._resource_listen_tasks.get(handle.mcp.id)
        if old is not None and not old.done():
            old.cancel()
            await asyncio.gather(old, return_exceptions=True)
        self._resource_listen_tasks[handle.mcp.id] = asyncio.create_task(
            self._run_resource_listen(handle, session, generation)
        )

    def _stop_resource_listen(self, handle: McpHandle) -> asyncio.Task[None] | None:
        """Cancel the listen driver, invalidate its generation, return its task.

        The task stays registered (cancelled) until the async join reaps
        it, so the _run outer finally can find it even when the sync stop
        already ran in the inner wait finally. Idempotent (fix round 1).
        """
        self._resource_listen_generations[handle.mcp.id] = (
            self._resource_listen_generations.get(handle.mcp.id, 0) + 1
        )
        task = self._resource_listen_tasks.get(handle.mcp.id)
        if task is not None and not task.done():
            task.cancel()
        return task

    async def _stop_and_join_resource_listen(self, handle: McpHandle) -> None:
        """Stop the listen driver and await its exit (all _run exit paths).

        Called from the _run outer finally: covers exits before the
        post-connect wait try (pre-try exceptions, cancellation) that
        never reach the inner stop.
        """
        task = self._stop_resource_listen(handle)
        if task is None:
            return
        try:
            await asyncio.gather(task, return_exceptions=True)
        finally:
            if self._resource_listen_tasks.get(handle.mcp.id) is task:
                self._resource_listen_tasks.pop(handle.mcp.id, None)

    async def _run_resource_listen(self, handle: McpHandle, session: Any, generation: int) -> None:
        """Consume one handle modern listen stream; re-listen on loss.

        ResourcesListChanged / PromptsListChanged schedule a primitives
        recapture (whose finalize fires the resources/prompts-changed
        hooks); ResourceUpdated for a
        still-desired uri fires the updated observer. SubscriptionLost
        triggers a recapture plus re-listen with the then-current filter.
        Any other failure degrades to reconnect-only change detection
        (the pre-T30b posture) instead of looping against a broken stream.
        """

        def _current() -> bool:
            return (
                self._resource_listen_generations.get(handle.mcp.id) == generation
                and handle.session is session
            )

        while _current():
            desired = tuple(
                sorted(self._downstream_resource_subscriptions.get(handle.mcp.id, set()))
            )
            caps_now = getattr(handle, "server_capabilities", None)
            try:
                async with self._listen_factory(
                    session,
                    resources_list_changed=(
                        caps_now is not None and getattr(caps_now, "resources", None) is not None
                    ),
                    prompts_list_changed=(
                        caps_now is not None and getattr(caps_now, "prompts", None) is not None
                    ),
                    resource_subscriptions=desired,
                ) as subscription:
                    async for event in subscription:
                        if not _current():
                            return
                        if isinstance(event, (ResourcesListChanged, PromptsListChanged)):
                            self._schedule_primitives_refresh(handle)
                        elif isinstance(event, ResourceUpdated):
                            still_desired = self._downstream_resource_subscriptions.get(
                                handle.mcp.id, set()
                            )
                            if event.uri in still_desired:
                                self._fire_resource_updated(handle, str(event.uri))
            except asyncio.CancelledError:
                raise
            except ListenNotSupportedError:
                logger.debug("downstream listen unsupported for mcp %s; degrading", handle.mcp.name)
                return
            except SubscriptionLost:
                logger.warning("downstream listen lost for mcp %s; re-listening", handle.mcp.name)
                if not _current():
                    return
                self._schedule_primitives_refresh(handle)
            except Exception:  # noqa: BLE001 - degrade, never loop-spam a broken stream
                logger.warning(
                    "downstream listen driver failed for mcp %s; degrading to reconnect-only",
                    handle.mcp.name,
                    exc_info=True,
                )
                return
            if not _current():
                return
            if self._listen_reconnect_delay_seconds > 0:
                await asyncio.sleep(self._listen_reconnect_delay_seconds)

    async def test_connection(
        self,
        mcp: Mcp,
        ws_slug: str = "",
    ) -> tuple[list[Tool], McpDiagnostic]:
        """Spawn an MCP container briefly, list its tools, then tear it down.

        A stdio container dies with its child process; an http container is
        detached, so it is removed explicitly before returning.
        """
        started_at = time.time()
        # A test must never mount the MCP's live persistent volume.
        cfg = self._launch_config(mcp, ws_slug, include_persistent=False)
        mcp_id = mcp.id
        runtime_diag = await self.runtime.preflight(cfg)
        if runtime_diag is not None:
            await self._record_event(
                mcp_id=mcp_id,
                operation="test",
                diagnostic=runtime_diag,
                started_at=started_at,
                finished_at=time.time(),
            )
            return [], runtime_diag

        preflight = preflight_container(cfg)
        if not preflight.ok:
            await self._record_event(
                mcp_id=mcp_id,
                operation="test",
                diagnostic=preflight.diagnostic,
                started_at=preflight.started_at,
                finished_at=preflight.finished_at,
            )
            return [], preflight.diagnostic

        name = container_name(f"test-{mcp_id}", "run")
        tools: list[Tool] = []
        diagnostic: McpDiagnostic | None = None
        try:
            conn = self._create_connection(mcp, cfg, name, ws_slug)
            async with conn.connect() as result:
                # Same namespacing safety gate as a live connect: a tool that
                # would be skipped live must not preview as available here.
                tools = self._filter_invalid_tool_names(
                    ws_slug=ws_slug,
                    slug=mcp_slug(mcp.name),
                    mcp_id=mcp_id,
                    mcp_name=mcp.name,
                    tools=result.tools,
                )
                diagnostic = replace(result.diagnostic, message="MCP test connected successfully.")
        except McpConnectionFailed as exc:
            diagnostic = exc.diagnostic
        except (ImageNotAvailable, ImagePullFailed) as exc:
            diagnostic = diagnostic_for_exception(exc, cfg, "image_pull")
        except (ContainerStartFailed, McpEndpointNotReady, ContainerRuntimeTimeout) as exc:
            diagnostic = diagnostic_for_exception(exc, cfg, "run")
        except Exception as exc:  # noqa: BLE001 - probe failure becomes the test diagnostic
            diagnostic = diagnostic_for_exception(exc, cfg, "run")
        finally:
            # A detached (http) container outlives its transport; a stdio
            # child is already gone when its transport exits. Removal is
            # best-effort either way, so reap unconditionally.
            await self._teardown_test_container(name)
        if diagnostic is None:  # pragma: no cover - defensive
            diagnostic = diagnostic_for_exception(
                RuntimeError("MCP test ended without a diagnostic"), cfg, "run"
            )
        # Exactly one audit event for every test outcome.
        await self._record_event(
            mcp_id=mcp_id,
            operation="test",
            diagnostic=diagnostic,
            started_at=started_at,
            finished_at=time.time(),
            tool_count=len(tools) if diagnostic.status == "ok" else 0,
        )
        return (tools if diagnostic.status == "ok" else []), diagnostic

    async def _teardown_test_container(self, name: str) -> None:
        """Best-effort removal of the throwaway container used by a test run."""
        try:
            await self.runtime.remove(name)
        except Exception:  # noqa: BLE001  (best-effort cleanup)
            logger.debug("test container cleanup skipped for %s", name)

    async def preflight_connection(self, mcp: Mcp, ws_slug: str = ""):
        cfg = self._launch_config(mcp, ws_slug)
        mcp_id = mcp.id
        runtime_diag = await self.runtime.preflight(cfg)
        if runtime_diag is not None:
            result = McpPreflightResult(
                ok=False,
                diagnostic=runtime_diag,
                env=resolve_env(cfg.env),
                executable_path=None,
                started_at=time.time(),
                finished_at=time.time(),
            )
        else:
            result = preflight_container(cfg)
        await self._record_event(
            mcp_id=mcp_id,
            operation="preflight",
            diagnostic=result.diagnostic,
            started_at=result.started_at,
            finished_at=result.finished_at,
        )
        return result
