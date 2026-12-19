"""Isolated checks for ClickHouseSchema: DDL, drift and retention ownership."""

from __future__ import annotations

import asyncio
import logging
import re

import pytest

from mcp_gateway.audit.clickhouse_schema import (
    _COLUMN_DDL,
    ClickHouseSchema,
    _column_type,
)


class _FakeResult:
    def __init__(self, rows: list | None = None) -> None:
        self.result_rows = rows or []


class _FakeClient:
    """Records DDL; answers column/TTL probes from the seeded table shape."""

    def __init__(self, *, columns: dict[str, str] | None = None, ttl_present: bool = False) -> None:
        self.columns = dict(columns if columns is not None else _expected_columns())
        self.commands: list[str] = []
        self._ttl_present = ttl_present
        self.fail_on_create = False

    async def command(self, sql: str, **_kwargs: object) -> None:
        if self.fail_on_create and sql.startswith("CREATE TABLE"):
            raise RuntimeError("clickhouse down")
        self.commands.append(sql)
        match = re.search(r"ADD COLUMN IF NOT EXISTS (\w+) (.+)$", sql)
        if match:
            self.columns[match.group(1)] = _column_type(match.group(2).strip())

    async def query(self, sql: str, parameters: dict | None = None) -> _FakeResult:
        if "system.columns" in sql:
            return _FakeResult(list(self.columns.items()))
        if "SHOW CREATE" in sql:
            tail = "TTL ts + toIntervalDay(30)\n" if self._ttl_present else ""
            return _FakeResult([(f"CREATE TABLE audit_logs (...)\n{tail}",)])
        return _FakeResult([])


def _expected_columns() -> dict[str, str]:
    return {name: _column_type(ddl) for name, ddl in _COLUMN_DDL.items()}


def _ensure(
    client: _FakeClient, *, retention_days: int = 90, schema: ClickHouseSchema | None = None
) -> list[str]:
    unit = schema or ClickHouseSchema(op_timeout=5)
    return asyncio.run(unit.ensure(client, database="gateway", retention_days=retention_days))


def test_ensure_creates_table_and_applies_ttl() -> None:
    client = _FakeClient()
    schema = ClickHouseSchema(op_timeout=5)
    issues = _ensure(client, retention_days=45, schema=schema)
    assert issues == []
    assert schema.drift == []
    assert schema.blocking is False
    assert any(c.startswith("CREATE TABLE IF NOT EXISTS audit_logs") for c in client.commands)
    assert "ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 45 DAY" in client.commands


def test_missing_column_is_added_and_reported() -> None:
    columns = _expected_columns()
    missing = next(iter(columns))
    del columns[missing]
    client = _FakeClient(columns=columns)
    schema = ClickHouseSchema(op_timeout=5)
    issues = _ensure(client, schema=schema)
    assert issues == [f"missing_column:{missing}"]
    assert schema.drift == issues
    assert schema.blocking is False
    assert any(f"ADD COLUMN IF NOT EXISTS {missing}" in c for c in client.commands)


def test_type_mismatch_blocks_without_alter() -> None:
    columns = _expected_columns()
    name = next(iter(columns))
    columns[name] = "Int32"
    client = _FakeClient(columns=columns)
    schema = ClickHouseSchema(op_timeout=5)
    issues = _ensure(client, schema=schema)
    assert len(issues) == 1 and issues[0].startswith(f"type_mismatch:{name}")
    assert schema.blocking is True
    assert not any("MODIFY COLUMN" in c or "ADD COLUMN" in c for c in client.commands)


def test_extra_column_is_reported_but_not_blocking() -> None:
    columns = _expected_columns()
    columns["legacy_column"] = "String"
    client = _FakeClient(columns=columns)
    schema = ClickHouseSchema(op_timeout=5)
    issues = _ensure(client, schema=schema)
    assert issues == ["extra_column:legacy_column"]
    assert schema.blocking is False


def test_retention_off_warns_when_table_has_ttl(caplog: pytest.LogCaptureFixture) -> None:
    client = _FakeClient(ttl_present=True)
    with caplog.at_level(logging.WARNING):
        issues = _ensure(client, retention_days=0)
    assert issues == []
    assert not any("MODIFY TTL" in c or "REMOVE TTL" in c for c in client.commands)
    hints = [getattr(record, "hint", "") for record in caplog.records]
    assert any("REMOVE TTL" in hint for hint in hints)


def test_ensure_failure_propagates_and_leaves_state_reset() -> None:
    client = _FakeClient()
    client.fail_on_create = True
    schema = ClickHouseSchema(op_timeout=5)
    schema.drift = ["stale"]
    schema.blocking = True
    with pytest.raises(RuntimeError, match="clickhouse down"):
        _ensure(client, schema=schema)
    assert schema.drift == []
    assert schema.blocking is False
