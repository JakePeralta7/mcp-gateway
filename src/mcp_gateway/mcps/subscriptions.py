"""Downstream resource-subscription intent and listen driver for McpManager.

Owns the desired subscription set per MCP (the agent edge's intent, replayed
after a reconnect), the legacy subscribe/unsubscribe calls, and the modern-era
listen driver (one task per MCP, generation-invalidated on every filter
rebuild). No DB access: the manager supplies the refresh/updated callbacks.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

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

from mcp_gateway.mcps.handle import McpHandle

logger = logging.getLogger(__name__)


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


class DownstreamSubscriptions:
    """Desired downstream subscription set + modern listen driver per MCP.

    The desired set is NOT cleared on disconnect: agent subscriptions survive
    a downstream reconnect and :meth:`restore` replays the intent onto the
    fresh session. The listen driver consumes ResourcesListChanged /
    PromptsListChanged / ResourceUpdated events; generations invalidate stale
    tasks after a filter rebuild so old and new streams never overlap.
    """

    def __init__(
        self,
        *,
        schedule_primitives_refresh: Callable[[McpHandle], None],
        fire_resource_updated: Callable[[McpHandle, str], None],
        listen_factory: Callable[..., Any] = _modern_listen,
        reconnect_delay_seconds: float = 1.0,
        max_reconnect_delay_seconds: float = 30.0,
        stable_stream_seconds: float = 10.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.schedule_primitives_refresh = schedule_primitives_refresh
        self.fire_resource_updated = fire_resource_updated
        self.listen_factory = listen_factory
        self.reconnect_delay_seconds = reconnect_delay_seconds
        self.max_reconnect_delay_seconds = max_reconnect_delay_seconds
        self.stable_stream_seconds = stable_stream_seconds
        # Test seam: the driver's only timing dependency, so backoff is
        # asserted deterministically without wall-clock sleeps.
        self._sleep = sleep
        # Desired downstream subscriptions per MCP id (original URIs).
        self._desired: dict[int, set[str]] = {}
        # One listen task per MCP; generations invalidate stale tasks.
        self._listen_tasks: dict[int, asyncio.Task[None]] = {}
        self._listen_generations: dict[int, int] = {}

    def desired(self, mcp_id: int) -> set[str]:
        """Copy of the desired ORIGINAL uri set for one MCP."""
        return set(self._desired.get(mcp_id, set()))

    def listen_task(self, mcp_id: int) -> asyncio.Task[None] | None:
        return self._listen_tasks.get(mcp_id)

    def listen_generation(self, mcp_id: int) -> int:
        return self._listen_generations.get(mcp_id, 0)

    async def subscribe(self, handle: McpHandle, uri: str) -> None:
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
        self._desired.setdefault(handle.mcp.id, set()).add(uri)
        if handle.era == "modern":
            await self.start_listen(handle)
            return
        try:
            await handle.session.subscribe_resource(uri)
        except Exception:
            # Roll back the desired-set add (fix round 1): the desired set
            # must equal the live downstream subscriptions after a failure,
            # or the reconnect restore would replay a subscription no agent
            # holds and a retry would double-subscribe downstream.
            desired = self._desired.get(handle.mcp.id)
            if desired is not None:
                desired.discard(uri)
                if not desired:
                    self._desired.pop(handle.mcp.id, None)
            raise

    async def unsubscribe(self, handle: McpHandle, uri: str) -> None:
        """Release one downstream subscription (refcount reached zero).

        Best-effort by design: the desired set is updated first, then the
        live session is told. A failure (dead session mid-teardown) is
        logged, never raised -- the agent-side unsubscribe has already
        succeeded, and the reconnect restore replays the CURRENT desired
        set, so a missed release cannot resurrect a dead subscription.
        """
        desired = self._desired.get(handle.mcp.id)
        if desired is not None:
            desired.discard(uri)
        if handle.era == "modern":
            await self.start_listen(handle)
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

    async def restore(self, handle: McpHandle) -> None:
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
        for uri in sorted(self._desired.get(handle.mcp.id, set())):
            try:
                await session.subscribe_resource(uri)
            except Exception:  # noqa: BLE001 - per-uri restore is best-effort
                logger.warning(
                    "downstream resource re-subscribe failed for mcp %s uri %s",
                    handle.mcp.name,
                    uri,
                    exc_info=True,
                )

    async def start_session(self, handle: McpHandle) -> None:
        """Apply subscription intent to a freshly connected session.

        One seam for the connect path: legacy handles replay the desired set
        with subscribe calls, modern handles start the listen driver. The
        desired set is never cleared here -- it survives reconnects.
        """
        await self.restore(handle)
        await self.start_listen(handle)

    def stop_session(self, handle: McpHandle) -> asyncio.Task[None] | None:
        """Stop the listen driver for a session that is ending (sync half)."""
        return self.stop_listen(handle)

    async def end_session(self, handle: McpHandle) -> None:
        """Stop and join the listen driver on every connection exit path."""
        await self.stop_and_join_listen(handle)

    async def start_listen(self, handle: McpHandle) -> None:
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
        generation = self._listen_generations.get(handle.mcp.id, 0) + 1
        self._listen_generations[handle.mcp.id] = generation
        old = self._listen_tasks.get(handle.mcp.id)
        if old is not None and not old.done():
            old.cancel()
            await asyncio.gather(old, return_exceptions=True)
        self._listen_tasks[handle.mcp.id] = asyncio.create_task(
            self._run_listen(handle, session, generation)
        )

    def stop_listen(self, handle: McpHandle) -> asyncio.Task[None] | None:
        """Cancel the listen driver, invalidate its generation, return its task.

        The task stays registered (cancelled) until the async join reaps
        it, so the _run outer finally can find it even when the sync stop
        already ran in the inner wait finally. Idempotent (fix round 1).
        """
        self._listen_generations[handle.mcp.id] = self._listen_generations.get(handle.mcp.id, 0) + 1
        task = self._listen_tasks.get(handle.mcp.id)
        if task is not None and not task.done():
            task.cancel()
        return task

    async def stop_and_join_listen(self, handle: McpHandle) -> None:
        """Stop the listen driver and await its exit (all _run exit paths).

        Called from the _run outer finally: covers exits before the
        post-connect wait try (pre-try exceptions, cancellation) that
        never reach the inner stop.
        """
        task = self.stop_listen(handle)
        if task is None:
            return
        try:
            await asyncio.gather(task, return_exceptions=True)
        finally:
            if self._listen_tasks.get(handle.mcp.id) is task:
                self._listen_tasks.pop(handle.mcp.id, None)

    def _reconnect_delay(self, consecutive_short_streams: int) -> float:
        """Exponential backoff for listen streams that keep ending immediately.

        A downstream whose listen stream completes/loses about once a second
        would otherwise re-open forever, and every re-open can fire a
        primitives recapture and a per-session list_changed fan-out. The
        first retry keeps the configured base delay; each further short
        stream doubles it up to max_reconnect_delay_seconds. A stream that
        lived stable_stream_seconds resets the sequence.
        """
        base = max(0.0, self.reconnect_delay_seconds)
        if consecutive_short_streams <= 1:
            return base
        cap = max(base, self.max_reconnect_delay_seconds)
        exponent = min(consecutive_short_streams - 1, 32)
        return min(cap, base * (2**exponent))

    async def _run_listen(self, handle: McpHandle, session: Any, generation: int) -> None:
        """Consume one handle modern listen stream; re-listen on loss.

        ResourcesListChanged / PromptsListChanged schedule a primitives
        recapture (whose finalize fires the resources/prompts-changed
        hooks); ResourceUpdated for a
        still-desired uri fires the updated observer. SubscriptionLost
        triggers a recapture plus re-listen with the then-current filter.
        Any other failure degrades to reconnect-only change detection
        (the pre-T30b posture) instead of looping against a broken stream.

        Re-open churn is backed off exponentially (see _reconnect_delay):
        a stream that ends within stable_stream_seconds counts as
        short-lived, so a downstream cycling its stream every second
        settles to at most one re-listen per max_reconnect_delay_seconds.
        Before a backed-off retry the primitives are recaptured, so a
        longer gap never serves a stale inventory; unchanged recaptures
        are hook-free (connection_runner).
        """

        def _current() -> bool:
            return (
                self._listen_generations.get(handle.mcp.id) == generation
                and handle.session is session
            )

        short_streams = 0
        while _current():
            desired = tuple(sorted(self._desired.get(handle.mcp.id, set())))
            caps_now = getattr(handle, "server_capabilities", None)
            started = time.monotonic()
            ended_lost = False
            try:
                async with self.listen_factory(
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
                            self.schedule_primitives_refresh(handle)
                        elif isinstance(event, ResourceUpdated):
                            still_desired = self._desired.get(handle.mcp.id, set())
                            if event.uri in still_desired:
                                self.fire_resource_updated(handle, str(event.uri))
            except asyncio.CancelledError:
                raise
            except ListenNotSupportedError:
                logger.debug("downstream listen unsupported for mcp %s; degrading", handle.mcp.name)
                return
            except SubscriptionLost:
                ended_lost = True
                logger.warning("downstream listen lost for mcp %s; re-listening", handle.mcp.name)
                if not _current():
                    return
                self.schedule_primitives_refresh(handle)
            except Exception:  # noqa: BLE001 - degrade, never loop-spam a broken stream
                logger.warning(
                    "downstream listen driver failed for mcp %s; degrading to reconnect-only",
                    handle.mcp.name,
                    exc_info=True,
                )
                return
            if not _current():
                return
            if time.monotonic() - started >= self.stable_stream_seconds:
                short_streams = 0
            else:
                short_streams += 1
                if not ended_lost:
                    # A gracefully completed stream that lasted almost no
                    # time may have missed changes after its last event:
                    # recapture once per backoff cycle so longer delays
                    # cannot serve a stale inventory.
                    self.schedule_primitives_refresh(handle)
            delay = self._reconnect_delay(short_streams)
            if delay > 0:
                await self._sleep(delay)
