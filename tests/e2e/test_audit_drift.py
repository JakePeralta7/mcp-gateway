"""E2E: ClickHouse audit schema drift detection (Task 15).

Pre-create audit_logs with a wrong column type (or a missing column) and
verify a fresh writer's schema ensure detects it: type mismatches are
reported and spool writes, missing columns are auto-added. The table is
shared across the suite (reset only truncates), so every ALTER here is
undone in a finally block.
"""

from __future__ import annotations

from pathlib import Path

import clickhouse_connect

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from tests.e2e.conftest import _clickhouse_target


def _sync_client() -> clickhouse_connect.driver.Client:
    host, port, database = _clickhouse_target()
    return clickhouse_connect.get_client(host=host, port=port, database=database)


def _writer(tmp_path: Path, spool_name: str) -> ClickHouseAuditWriter:
    host, port, database = _clickhouse_target()
    return ClickHouseAuditWriter(
        url=f"http://{host}:{port}",
        database=database,
        spool_path=tmp_path / spool_name,
    )


async def _seed_table(tmp_path: Path) -> None:
    """Create audit_logs via a throwaway writer if the reset has not yet."""
    writer = _writer(tmp_path, "seed-spool.jsonl")
    try:
        await writer.init()
    finally:
        await writer.close()


async def test_type_drift_detected_and_writes_spool(fresh_db, tmp_path: Path) -> None:
    await _seed_table(tmp_path)
    ch = _sync_client()
    try:
        # DEFAULT is required when converting a Nullable column to non-nullable.
        ch.command("ALTER TABLE audit_logs MODIFY COLUMN duration_ms String DEFAULT ''")

        writer = _writer(tmp_path, "drift-spool.jsonl")
        try:
            await writer.init()
            issues = await writer._ensure_schema()
            assert any(
                issue.startswith("type_mismatch:duration_ms") for issue in issues
            ), issues
            assert writer.schema_drift == issues

            await writer.insert(
                actor_type="agent",
                actor_id="7",
                actor_name="drift-agent",
                operation="tool_call",
                details={"tool": "echo"},
            )
            # Write spooled (spool file holds the row), nothing in ClickHouse.
            assert writer._spool.size() == 1
            rows = ch.query(
                "SELECT count() FROM audit_logs WHERE actor_name = 'drift-agent'"
            ).result_rows
            assert rows[0][0] == 0
        finally:
            await writer.close()
    finally:
        # Restore the shared table even on assertion failure.
        ch.command(
            "ALTER TABLE audit_logs MODIFY COLUMN duration_ms Nullable(Int32) DEFAULT NULL"
        )
        ch.close()


async def test_missing_column_added_at_ensure(fresh_db, tmp_path: Path) -> None:
    await _seed_table(tmp_path)
    ch = _sync_client()
    try:
        ch.command("ALTER TABLE audit_logs DROP COLUMN details")

        writer = _writer(tmp_path, "missing-spool.jsonl")
        try:
            await writer.init()
            assert "missing_column:details" in writer.schema_drift

            columns = {
                row[0]
                for row in ch.query(
                    "SELECT name FROM system.columns WHERE table = 'audit_logs'"
                ).result_rows
            }
            assert "details" in columns

            await writer.insert(
                actor_type="agent",
                actor_id="7",
                actor_name="missing-col-agent",
                operation="tool_call",
                details={"tool": "echo"},
            )
            rows = ch.query(
                "SELECT count() FROM audit_logs WHERE actor_name = 'missing-col-agent'"
            ).result_rows
            assert rows[0][0] == 1
        finally:
            await writer.close()
    finally:
        ch.close()
