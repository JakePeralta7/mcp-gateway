"""HA safety tests: runtime leases, spool crash-safety, notifier convergence."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.audit.spool import SpoolRelay
from mcp_gateway.config_notifier import ResourceNotifier
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.db import session as db_session
from mcp_gateway.db.revisioned import CATALOG_RESOURCE, CONFIG_RESOURCE
from mcp_gateway.mcps import leases
from mcp_gateway.mcps.catalog_store import catalog_store
from tests.e2e.conftest import (
    _clickhouse_target,
    bootstrap_and_login,
    create_mcp,
    get_workspace,
)


def test_runtime_leases_are_exclusive_and_expiring(client: TestClient) -> None:
    bootstrap_and_login(client)
    mcp = create_mcp(client, "lease-target", get_workspace(client)["id"])
    factory = db_session.session_factory
    assert factory is not None

    async def _scenario() -> None:
        # The app owns the MCP after creation; clear it to simulate handover.
        async with factory() as db:
            await db.execute(
                text("DELETE FROM mcp_runtime_leases WHERE mcp_id = :id"),
                {"id": mcp["id"]},
            )
            await db.commit()
        assert await leases.try_acquire(factory, mcp["id"], "replica-a") is True
        assert await leases.try_acquire(factory, mcp["id"], "replica-b") is False
        assert await leases.owner_hints(factory, mcp["workspace_id"]) == {mcp["id"]: "replica-a"}

        # Simulate a crashed owner: an expired lease can be taken over.
        async with factory() as db:
            await db.execute(
                text(
                    "UPDATE mcp_runtime_leases SET expires_at = now() - interval '1 second' "
                    "WHERE mcp_id = :id"
                ),
                {"id": mcp["id"]},
            )
            await db.commit()
        assert await leases.try_acquire(factory, mcp["id"], "replica-b") is True

        # Releasing another replica's lease must be a no-op.
        await leases.release(factory, mcp["id"], "replica-a")
        assert await leases.non_owner_hint(factory, mcp["workspace_id"], "replica-a") == (
            "replica-b"
        )
        assert await leases.non_owner_hint(factory, mcp["workspace_id"], "replica-b") is None

        await leases.release_all(factory, "replica-b")
        assert await leases.owner_hints(factory, mcp["workspace_id"]) == {}

    asyncio.run(_scenario())


async def test_spool_replays_remainder_and_recovers_inflight(tmp_path: Path) -> None:
    path = tmp_path / "spool.jsonl"
    relay = SpoolRelay(path)
    rows = [{"id": "one"}, {"id": "two"}, {"id": "three"}]
    relay.write(rows[0])
    relay.write(rows[1])
    relay.write(rows[2])

    inserted: list[str] = []

    class Writer:
        async def _do_insert(self, row: dict) -> None:
            if row["id"] == "two":
                raise RuntimeError("clickhouse down")
            inserted.append(row["id"])

    assert await relay.drain(Writer()) is False  # type: ignore[arg-type]
    assert inserted == ["one"]
    remaining = [json.loads(line)["id"] for line in path.read_text().splitlines()]
    assert remaining == ["two", "three"]
    assert not list(tmp_path.glob("*.draining-*"))

    # A crash mid-replay leaves the draining file. A later drain tick (not just
    # construction) must fold it back in and replay it.
    relay2 = SpoolRelay(path)
    draining = tmp_path / f"{path.name}.draining-deadbeef"
    draining.write_text('{"id": "four"}\n', encoding="utf-8")
    assert relay2.size() == 2

    class RecoveryWriter:
        async def _do_insert(self, row: dict) -> None:
            inserted.append(row["id"])

    assert await relay2.drain(RecoveryWriter())  # type: ignore[arg-type]
    assert inserted == ["one", "two", "three", "four"]
    assert relay2.size() == 0
    assert not draining.exists()
    assert not list(tmp_path.glob("*.draining-*"))


async def test_spool_recreates_client_after_database_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host, port, database = _clickhouse_target()
    writer = ClickHouseAuditWriter(
        url=f"http://{host}:{port}",
        database=database,
        spool_path=tmp_path / "spool.jsonl",
    )
    writer._spool.write(
        {"id": "11111111-1111-1111-1111-111111111111", "operation": "tool_call"}
    )

    class _Result:
        result_rows = [[0]]

    class _BrokenClient:
        async def query(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("Code: 60. DB::Exception: Unknown database")

        async def close(self) -> None:
            return None

    class _HealthyClient:
        def __init__(self) -> None:
            self.rows: list[object] = []

        async def query(self, *args: object, **kwargs: object) -> _Result:
            return _Result()

        async def insert(self, *args: object, **kwargs: object) -> None:
            self.rows.append(args)

        async def close(self) -> None:
            return None

    healthy = _HealthyClient()
    writer._client = _BrokenClient()  # type: ignore[assignment]
    writer._schema_ready = True

    async def _create_client() -> None:
        writer._client = healthy  # type: ignore[assignment]
        writer._schema_ready = True

    monkeypatch.setattr(writer, "_create_client", _create_client)

    # First drain against the broken client inserts nothing and keeps the row
    # spooled; the next drain recreates a healthy client and inserts it.
    await writer.drain_spool()
    assert len(healthy.rows) == 0
    assert writer._spool.size() == 1

    await writer.drain_spool()
    assert len(healthy.rows) == 1
    assert writer._spool.size() == 0


def _clickhouse_writer(spool_path: Path) -> ClickHouseAuditWriter:
    host, port, database = _clickhouse_target()
    return ClickHouseAuditWriter(
        url=f"http://{host}:{port}",
        database=database,
        spool_path=spool_path,
    )


def _ch_count_for_id(row_id: str) -> int:
    """Count real ClickHouse audit rows with this id (sync test client)."""
    import clickhouse_connect

    host, port, database = _clickhouse_target()
    ch = clickhouse_connect.get_client(host=host, port=port, database=database)
    try:
        result = ch.query(
            "SELECT count() FROM audit_logs WHERE id = {id:UUID}",
            parameters={"id": row_id},
        )
        return int(result.result_rows[0][0])
    finally:
        ch.close()


def _spooled_tool_call_row() -> dict:
    return ClickHouseAuditWriter._build_row(
        actor_type="agent",
        actor_id="7",
        actor_name="ha-agent",
        operation="tool_call",
        status="ok",
        reason=None,
        details={"tool": "echo", "message": "ha"},
        workspace_id=None,
        ip="127.0.0.1",
        user_agent="ha-test",
    )


async def test_each_replica_spool_drains_to_real_clickhouse(
    fresh_db, tmp_path: Path
) -> None:
    # Every replica drains its own spool file into the real audit_logs table.
    for replica in ("replica-a", "replica-b"):
        writer = _clickhouse_writer(
            tmp_path / f"mcp_gateway_audit_spool-{replica}.jsonl"
        )
        try:
            await writer.init()
            row = _spooled_tool_call_row()
            assert writer._spool.write(row)
            await writer.drain_spool()
            assert writer._spool.size() == 0
            assert _ch_count_for_id(str(row["id"])) == 1
        finally:
            await writer.close()


async def test_spool_replay_is_idempotent_against_real_clickhouse(
    fresh_db, tmp_path: Path
) -> None:
    # Replaying the same spooled row after a crash must not duplicate it:
    # drain twice and assert exactly one ClickHouse row for the id.
    writer = _clickhouse_writer(tmp_path / "spool.jsonl")
    try:
        await writer.init()
        row = _spooled_tool_call_row()
        row_id = str(row["id"])

        assert writer._spool.write(row)
        await writer.drain_spool()
        assert writer._spool.size() == 0
        assert _ch_count_for_id(row_id) == 1

        # Simulate a crash after the insert committed but before the spool
        # checkpoint landed: the same row is spooled and replayed again.
        assert writer._spool.write(row)
        await writer.drain_spool()
        assert writer._spool.size() == 0
        assert _ch_count_for_id(row_id) == 1

        await writer.drain_spool()
        assert _ch_count_for_id(row_id) == 1
    finally:
        await writer.close()


@pytest.mark.parametrize("resource_name", ["config", "catalog"])
async def test_notifier_converges_on_remote_update(fresh_db, resource_name: str) -> None:
    from mcp_gateway.db.session import engine

    assert engine is not None
    assert db_session.session_factory is not None
    resource = CONFIG_RESOURCE if resource_name == "config" else CATALOG_RESOURCE
    store: ConfigStore | None = None
    if resource_name == "config":
        store = ConfigStore.instance()
        await store.start(db_session.session_factory)
        baseline = store.revision
    else:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO catalog_state (id, revision) VALUES (1, 1) "
                    "ON CONFLICT (id) DO NOTHING"
                )
            )
        await catalog_store.start(db_session.session_factory)
        baseline = catalog_store.revision

    seen: list[int] = []
    event = asyncio.Event()

    async def callback(revision: int) -> None:
        seen.append(revision)
        if revision > baseline:
            event.set()

    notifier = ResourceNotifier(
        resource.channel, f"test-{resource_name}", resource.revision_sql
    )
    notifier.subscribe(callback)
    await notifier.start(engine)
    try:
        if resource_name == "config":
            assert store is not None
            new_revision = await store.update(
                {"app_name": "HA Gateway"}, expected_revision=baseline, actor="ha-test"
            )
            assert new_revision == baseline + 1
        else:
            await catalog_store.create(
                {
                    "key": f"ha-notifier-{uuid4().hex[:8]}",
                    "name": "HA notifier test",
                    "description": "Temporary catalog entry",
                    "image": "example.invalid/test:latest",
                    "command": [],
                    "env": [],
                    "persistent": False,
                    "tool_annotations": {},
                    "transport": "stdio",
                    "path": "/mcp",
                    "publish": True,
                    "headers": {},
                },
                actor="ha-test",
                expected_revision=baseline,
            )
        await asyncio.wait_for(event.wait(), timeout=10)
        assert baseline + 1 in seen
    finally:
        await notifier.stop()


async def test_notifier_dispatches_notifications_and_polls(fresh_db) -> None:
    from mcp_gateway.db.session import engine

    assert engine is not None
    event = asyncio.Event()
    seen: list[int] = []

    async def callback(revision: int) -> None:
        seen.append(revision)
        event.set()

    notifier = ResourceNotifier(
        "mcp_gateway_ha_test", "test", "SELECT 42", poll_interval=0.1, health_interval=0.1
    )
    notifier.subscribe(callback)
    await notifier.start(engine)
    try:
        await asyncio.wait_for(event.wait(), timeout=10)
        assert 42 in seen

        # Polling alone converges even with no NOTIFY at all.
        event.clear()
        await asyncio.wait_for(event.wait(), timeout=10)
        assert seen.count(42) >= 2
    finally:
        await notifier.stop()
