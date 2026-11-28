"""Every replica must replay its own audit spool, not just the elected leader."""

from __future__ import annotations

import pytest

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.audit.spool import SpoolRelay


@pytest.mark.asyncio
async def test_each_replica_drains_its_own_spool(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inserted: list[str] = []

    for replica in ("replica-a", "replica-b"):
        writer = ClickHouseAuditWriter(
            url="http://127.0.0.1:8123",
            database="gateway_test",
            spool_path=tmp_path / f"mcp_gateway_audit_spool-{replica}.jsonl",
        )
        writer._client = object()  # type: ignore[assignment] - bypass network in unit test
        writer._schema_ready = True
        assert writer._spool.write({"id": replica, "operation": "tool_call"})

        async def _fake_insert(row: dict) -> None:
            inserted.append(row["id"])

        async def _fake_has_id(row_id: str) -> bool:
            return False

        monkeypatch.setattr(writer, "_do_insert", _fake_insert)
        monkeypatch.setattr(writer, "_has_id", _fake_has_id)
        await writer.drain_spool()

    assert set(inserted) == {"replica-a", "replica-b"}


@pytest.mark.asyncio
async def test_replay_skips_rows_already_in_clickhouse(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = ClickHouseAuditWriter(
        url="http://127.0.0.1:8123",
        database="gateway_test",
        spool_path=tmp_path / "spool.jsonl",
    )
    writer._client = object()  # type: ignore[assignment] - bypass network in unit test
    writer._schema_ready = True
    row_id = "11111111-1111-4111-8111-111111111111"
    assert writer._spool.write({"id": row_id, "operation": "tool_call"})

    async def _fake_has_id(found_id: str) -> bool:
        return found_id == row_id

    async def _unexpected_insert(row: dict) -> None:
        raise AssertionError("a duplicate row must not be inserted again")

    monkeypatch.setattr(writer, "_has_id", _fake_has_id)
    monkeypatch.setattr(writer, "_do_insert", _unexpected_insert)
    await writer.drain_spool()

    assert writer._spool.size() == 0
    assert not list(tmp_path.glob("*.draining-*"))


@pytest.mark.asyncio
async def test_has_id_checks_clickhouse_for_existing_row(tmp_path) -> None:
    class FakeResult:
        result_rows = [(1,)]

    class FakeClient:
        def __init__(self) -> None:
            self.sql = ""
            self.params: dict = {}

        async def query(self, sql: str, parameters: dict | None = None) -> FakeResult:
            self.sql = sql
            self.params = parameters or {}
            return FakeResult()

    writer = ClickHouseAuditWriter(
        url="http://127.0.0.1:8123",
        database="gateway_test",
        spool_path=tmp_path / "spool.jsonl",
    )
    client = FakeClient()
    writer._client = client  # type: ignore[assignment] - bypass network in unit test
    row_id = "22222222-2222-4222-8222-222222222222"

    assert await writer._has_id(row_id) is True
    assert "WHERE id = {id:UUID}" in client.sql
    assert client.params == {"id": row_id}
    # Legacy rows with non-UUID ids cannot be checked; treat them as absent.
    assert await writer._has_id("legacy-id") is False


def test_spool_write_reports_failure(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = SpoolRelay(tmp_path / "spool.jsonl")

    def _fail(rows: list[dict]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(relay, "_append_rows", _fail)
    assert relay.write({"id": "lost-row"}) is False
