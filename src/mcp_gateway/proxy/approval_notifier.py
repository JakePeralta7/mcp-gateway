"""Cross-replica wakeups for HITL approval decisions.

While a tool call waits for a human decision, the approver may be served by a
*different* gateway replica than the one blocked on the call. Naively polling
the ``tool_approvals`` table every second multiplies database load by the
number of in-flight approvals, which does not scale horizontally.

Instead the decision endpoints emit a Postgres ``NOTIFY`` (delivered on
commit) and every replica keeps a dedicated ``LISTEN`` connection that wakes
the matching local waiter immediately. The listener runs on a dedicated
NullPool engine (never the main pool) and is re-established with exponential
backoff when the connection drops, mirroring ``ResourceNotifier``; a health
ping detects a silently dead asyncpg connection, and each (re)connect wakes
all local waiters to re-inspect their approval rows (decisions emitted while
disconnected were missed). A periodic 1-second
fallback poll in the waiters remains as belt-and-suspenders so a dropped
notification can never strand a caller.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

from mcp_gateway.listen import ListenConnection

logger = logging.getLogger(__name__)

#: Postgres notification channel used to broadcast approval decisions.
CHANNEL = "mcp_gateway_approvals"


class ApprovalNotifier:
    """Fan out approval-decision notifications to local waiters.

    One instance is shared by the whole process: the approver endpoints emit
    the database notification, and the ``LISTEN`` task running here wakes any
    coroutine that subscribed to the same ``approval_id``.
    """

    def __init__(self, *, health_interval: float = 5.0) -> None:
        self._waiters: dict[int, set[asyncio.Event]] = {}
        self._listen = ListenConnection(
            channel=CHANNEL,
            label="HITL approval decisions",
            on_notification=self._on_notification,
            health_interval=health_interval,
            on_open=self._wake_all_waiters,
        )
        self._started = False
        self._loop: asyncio.AbstractEventLoop | None = None

    # --- compatibility seams ---------------------------------------------
    # The listener owns this state now; tests still use the historical names.

    @property
    def _engine(self) -> Any:
        return self._listen.engine

    @_engine.setter
    def _engine(self, value: Any) -> None:
        self._listen.engine = value

    @property
    def _connection(self) -> Any:
        return self._listen.connection

    @property
    def _stopping(self) -> bool:
        return self._listen.stopping

    @_stopping.setter
    def _stopping(self, value: bool) -> None:
        self._listen.stopping = value

    # --- waiter API ------------------------------------------------------

    def subscribe(self, approval_id: int) -> asyncio.Event:
        """Register interest in a decision for ``approval_id``."""
        event = asyncio.Event()
        self._waiters.setdefault(approval_id, set()).add(event)
        return event

    def unsubscribe(self, approval_id: int, event: asyncio.Event) -> None:
        """Drop a subscription created by :meth:`subscribe`."""
        waiters = self._waiters.get(approval_id)
        if not waiters:
            return
        waiters.discard(event)
        if not waiters:
            self._waiters.pop(approval_id, None)

    def notify_local(self, approval_id: int) -> None:
        """Wake local waiters for ``approval_id`` (used after a local commit)."""
        for event in tuple(self._waiters.get(approval_id, ())):
            event.set()

    def _wake_all_waiters(self) -> None:
        """Wake waiters for every subscribed approval (reconnect re-inspect)."""
        for approval_id in tuple(self._waiters):
            self.notify_local(approval_id)

    # --- lifecycle -------------------------------------------------------

    async def start(self, engine) -> None:
        """Open the dedicated LISTEN connection and start the reconnect loop.

        Fail-open: if the listener cannot be established immediately the
        waiters simply fall back to polling and the background loop keeps
        retrying with backoff, so a startup problem never blocks the gateway.
        The initial connection is attempted synchronously so ``start()``
        returning means the listener is (usually) already live.
        """
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        self._started = True
        await self._listen.start(engine, open_first=True)
        logger.info("HITL approval listener started on channel %s", CHANNEL)

    async def stop(self) -> None:
        """Close the LISTEN connection and drop the listener."""
        self._started = False
        await self._listen.stop()
        self._waiters.clear()

    async def _listen_loop(self) -> None:
        await self._listen.run()

    async def _open_listener(self) -> None:
        await self._listen.open()

    async def _close_connection(self) -> None:
        await self._listen.close()

    # --- notification handling ------------------------------------------

    def _on_notification(
        self,
        _connection: object,
        _pid: int,
        _channel: str,
        payload: str,
    ) -> None:
        """Asyncpg listener callback (runs on the listener connection)."""
        try:
            approval_id = int(payload)
        except TypeError, ValueError:
            logger.warning("Ignoring malformed approval notification %r", payload)
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self.notify_local(approval_id)
        else:  # pragma: no cover - listener runs on the owning loop
            loop.call_soon_threadsafe(self.notify_local, approval_id)

    def subscriber_count(self) -> int:
        """Number of distinct approval ids currently subscribed."""
        return len(self._waiters)

    def _waiters_for(self, approval_id: int) -> Iterable[asyncio.Event]:
        return tuple(self._waiters.get(approval_id, ()))


#: Process-wide notifier shared by the gatekeeper and approval API.
notifier = ApprovalNotifier()
