"""E2E: cross-replica HITL approval notifier (Postgres LISTEN/NOTIFY)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from mcp_gateway.db import session as db_session
from mcp_gateway.proxy.approval_notifier import CHANNEL, ApprovalNotifier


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
async def test_listener_reconnects_after_connection_drop(fresh_db) -> None:
    # The reconnect loop (mirroring ResourceNotifier) must re-establish a
    # dropped LISTEN connection instead of silently degrading to polling.
    assert db_session.engine is not None
    assert db_session.session_factory is not None

    notifier = ApprovalNotifier(health_interval=0.2)
    await notifier.start(db_session.engine)
    event = notifier.subscribe(987655)
    try:
        dropped = notifier._connection
        assert dropped is not None
        await dropped.close()  # simulate a dropped LISTEN connection

        # The health ping detects the drop and the loop reconnects.
        async def _wait_reconnected() -> None:
            while (  # noqa: ASYNC110 - polling reconnect state in a test
                notifier._connection is None or notifier._connection is dropped
            ):
                await asyncio.sleep(0.1)

        await asyncio.wait_for(_wait_reconnected(), timeout=15)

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
