"""E2E: cross-replica HITL approval notifier (Postgres LISTEN/NOTIFY)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from app.db import session as db_session
from app.proxy.approval_notifier import CHANNEL, ApprovalNotifier


def test_local_notify_wakes_waiter() -> None:
    notifier = ApprovalNotifier()
    event = notifier.subscribe(42)
    assert notifier.subscriber_count() == 1
    notifier.notify_local(42)
    assert event.is_set()
    notifier.unsubscribe(42, event)
    assert notifier.subscriber_count() == 0


@pytest.mark.asyncio
async def test_pg_notify_wakes_waiter_across_connections(fresh_db) -> None:
    assert db_session.engine is not None
    assert db_session.session_factory is not None

    notifier = ApprovalNotifier()
    await notifier.start(db_session.engine)
    event = notifier.subscribe(987654)
    try:
        async with db_session.session_factory() as db:
            await db.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": CHANNEL, "payload": "987654"},
            )
            await db.commit()
        await asyncio.wait_for(event.wait(), timeout=5)
        assert event.is_set()
    finally:
        notifier.unsubscribe(987654, event)
        await notifier.stop()


@pytest.mark.asyncio
async def test_health_probe_ends_its_transaction(fresh_db) -> None:
    """The LISTEN connection must never stay idle-in-transaction.

    The periodic SELECT 1 probe autobegins a transaction; without an explicit
    rollback the backend sits "idle in transaction" forever, pinning a
    snapshot and blocking vacuum on every replica.
    """
    assert db_session.engine is not None
    assert db_session.session_factory is not None

    notifier = ApprovalNotifier(health_interval=0.1)
    probed = asyncio.Event()
    sleeps = 0

    async def _fake_sleep(_delay: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps == 1:
            return  # let the first health probe run immediately
        probed.set()
        await asyncio.Event().wait()

    notifier._listen._sleep = _fake_sleep
    await notifier.start(db_session.engine)
    try:
        driver = notifier._listen.raw_driver
        assert driver is not None
        pid = driver.get_server_pid()
        # The second sleep only starts after the health probe and its
        # rollback have completed, so this barrier is deterministic.
        await asyncio.wait_for(probed.wait(), timeout=5)

        async with db_session.session_factory() as db:
            row = (
                await db.execute(
                    text("SELECT state, xact_start FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": pid},
                )
            ).one()
        assert row.xact_start is None
        assert row.state == "idle"
    finally:
        await notifier.stop()


@pytest.mark.asyncio
async def test_listener_reconnects_after_connection_drop(fresh_db) -> None:
    """Dropping the LISTEN connection reconnects instead of degrading; fails if reconnect stalls."""
    # The reconnect loop (mirroring ResourceNotifier) must re-establish a
    # dropped LISTEN connection instead of silently degrading to polling.
    assert db_session.engine is not None
    assert db_session.session_factory is not None

    notifier = ApprovalNotifier(health_interval=0.2)
    reconnected = asyncio.Event()
    original_open = notifier._listen.open

    async def _observed_open() -> None:
        await original_open()
        reconnected.set()

    notifier._listen.open = _observed_open  # type: ignore[method-assign]

    async def _yield_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    await notifier.start(db_session.engine)
    event = notifier.subscribe(987655)
    try:
        dropped = notifier._connection
        assert dropped is not None
        reconnected.clear()
        await dropped.close()  # simulate a dropped LISTEN connection

        # The health loop reconnects after the dropped connection fails.
        notifier._listen._sleep = _yield_sleep
        await asyncio.wait_for(reconnected.wait(), timeout=15)

        async with db_session.session_factory() as db:
            await db.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": CHANNEL, "payload": "987655"},
            )
            await db.commit()
        await asyncio.wait_for(event.wait(), timeout=5)
        assert event.is_set()
    finally:
        notifier.unsubscribe(987655, event)
        await notifier.stop()
