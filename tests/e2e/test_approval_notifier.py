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
