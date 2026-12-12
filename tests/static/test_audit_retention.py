"""Service-free checks for audit retention TTL, argument modes, spool perms.

Covers Task 11: the ClickHouse TTL DDL builder and its application at schema
ensure (fake client, following test_audit_guard_credentials.py), the
``keys_hash`` row shape at the normalize/build layer, spool file modes, and
the config-registry defaults that must preserve historic behaviour
(retention off, full arguments).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from pathlib import Path

import pytest

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter, _ttl_ddl
from mcp_gateway.audit.schema import normalize_event
from mcp_gateway.audit.spool import SpoolRelay
from mcp_gateway.config_registry import CONFIG_SPECS, STATIC_DEFAULTS
from mcp_gateway.proxy.audit import hash_args

TOOL_DETAILS = {
    "tool": "echo",
    "mcp_id": 3,
    "mcp_name": "audit-everything",
    "arguments": {"message": "hello", "secret": "s3cr3t-value"},
}


def _normalize(details: dict, *, arguments_mode: str = "full", operation: str = "tool_call"):
    return normalize_event(
        operation=operation,
        status="ok",
        reason=None,
        details=dict(details),
        workspace_id=1,
        actor_type="agent",
        actor_id="7",
        arguments_mode=arguments_mode,
    )


# -- TTL builder ------------------------------------------------------------


def test_ttl_ddl_builder() -> None:
    assert _ttl_ddl(0) is None
    assert _ttl_ddl(-5) is None
    ddl = _ttl_ddl(30)
    assert ddl == "ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 30 DAY"


class _FakeResult:
    def __init__(self, rows: list | None = None) -> None:
        self.result_rows = rows or []


class _FakeClient:
    """Records DDL; answers column/TTL probes from the seeded table shape."""

    def __init__(self, *, ttl_present: bool = False) -> None:
        self.commands: list[str] = []
        self._ttl_present = ttl_present

    async def command(self, sql: str, **_kwargs: object) -> None:
        self.commands.append(sql)

    async def query(self, sql: str, parameters: dict | None = None) -> _FakeResult:
        if "SHOW CREATE" in sql:
            tail = "TTL ts + toIntervalDay(30)\n" if self._ttl_present else ""
            return _FakeResult([(f"CREATE TABLE audit_logs (...)\n{tail}",)])
        # Pretend every column exists with its expected type so
        # _ensure_columns issues no ALTERs and reports no drift.
        from mcp_gateway.audit.clickhouse import _COLUMN_DDL, _column_type

        return _FakeResult([(name, _column_type(ddl)) for name, ddl in _COLUMN_DDL.items()])

    async def close(self) -> None:
        return None


def _writer_with_fake_client(
    tmp_path: Path, *, ttl_present: bool = False, **kwargs: object
) -> tuple[ClickHouseAuditWriter, _FakeClient]:
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
        **kwargs,  # type: ignore[arg-type]
    )
    fake = _FakeClient(ttl_present=ttl_present)
    writer._client = fake  # type: ignore[assignment]
    return writer, fake


def test_schema_ensure_applies_ttl_when_retention_set(tmp_path: Path) -> None:
    writer, fake = _writer_with_fake_client(tmp_path, retention_days=45)
    asyncio.run(writer._ensure_schema())
    ttl_commands = [c for c in fake.commands if "MODIFY TTL" in c]
    assert ttl_commands == ["ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 45 DAY"]
    assert writer._schema_ready is True


def test_schema_ensure_skips_ttl_and_warns_about_leftover_ttl(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Knob back at 0 but a TTL from an earlier retention window is still on
    # the table: no TTL is applied or removed, and the operator is warned
    # that removal is a manual ALTER.
    writer, fake = _writer_with_fake_client(tmp_path, retention_days=0, ttl_present=True)
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.audit.clickhouse"):
        asyncio.run(writer._ensure_schema())
    assert not any("MODIFY TTL" in c or "REMOVE TTL" in c for c in fake.commands)
    hints = [getattr(record, "hint", "") for record in caplog.records]
    assert any("REMOVE TTL" in hint for hint in hints)


def test_schema_ensure_quiet_when_no_ttl_and_retention_off(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    writer, fake = _writer_with_fake_client(tmp_path, retention_days=0)
    with caplog.at_level(logging.WARNING, logger="mcp_gateway.audit.clickhouse"):
        asyncio.run(writer._ensure_schema())
    assert not any("TTL" in c for c in fake.commands)
    assert "clickhouse_audit_ttl_not_applied" not in caplog.text


# -- arguments modes ----------------------------------------------------------


def test_full_mode_keeps_complete_arguments() -> None:
    event = _normalize(TOOL_DETAILS)
    assert event["data"]["arguments"] == {"message": "hello", "secret": "s3cr3t-value"}
    assert "arg_keys" not in event["data"]


def test_keys_hash_mode_stores_only_keys_and_hash() -> None:
    event = _normalize(TOOL_DETAILS, arguments_mode="keys_hash")
    data = event["data"]
    assert "arguments" not in data
    assert data["arg_keys"] == ["message", "secret"]
    assert data["args_hash"] == hash_args({"message": "hello", "secret": "s3cr3t-value"})
    payload = json.dumps(data)
    assert "s3cr3t-value" not in payload
    assert "hello" not in payload


def test_keys_hash_mode_preserves_caller_supplied_args_hash() -> None:
    event = _normalize({**TOOL_DETAILS, "args_hash": "caller-hash"}, arguments_mode="keys_hash")
    assert event["data"]["args_hash"] == "caller-hash"
    assert event["data"]["arg_keys"] == ["message", "secret"]


def test_keys_hash_mode_does_not_touch_non_tool_operations() -> None:
    event = _normalize(
        {"arguments": {"k": "v"}},
        arguments_mode="keys_hash",
        operation="mcp_created",
    )
    assert event["data"]["arguments"] == {"k": "v"}


def test_build_row_applies_keys_hash_mode(tmp_path: Path) -> None:
    # Row-build is where CH rows and spool copies diverge from the raw details,
    # so the writer's mode must already be applied there.
    row = ClickHouseAuditWriter._build_row(
        actor_type="agent",
        actor_id="7",
        actor_name="agent-1",
        operation="tool_call",
        status="ok",
        reason=None,
        details=dict(TOOL_DETAILS),
        workspace_id=1,
        ip="127.0.0.1",
        user_agent="test",
        arguments_mode="keys_hash",
    )
    details = json.loads(row["details"])
    assert details["arg_keys"] == ["message", "secret"]
    assert details["args_hash"] == hash_args(TOOL_DETAILS["arguments"])
    assert "s3cr3t-value" not in row["details"]
    assert "arguments" not in details


def test_build_row_default_mode_keeps_full_arguments() -> None:
    row = ClickHouseAuditWriter._build_row(
        actor_type="agent",
        actor_id="7",
        actor_name="agent-1",
        operation="tool_call",
        status="ok",
        reason=None,
        details=dict(TOOL_DETAILS),
        workspace_id=1,
        ip="127.0.0.1",
        user_agent="test",
    )
    assert json.loads(row["details"])["arguments"] == TOOL_DETAILS["arguments"]


# -- spool perms --------------------------------------------------------------


def test_spool_dir_and_file_modes(tmp_path: Path) -> None:
    spool_path = tmp_path / "new-spool-dir" / "spool.jsonl"
    relay = SpoolRelay(spool_path)
    assert relay.write({"id": "row-1"})
    if os.name == "posix":
        assert stat.S_IMODE(spool_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(spool_path.stat().st_mode) == 0o600
    # Content round-trips regardless of platform mode support.
    assert relay.size() == 1


# -- registry defaults preserve historic behaviour -----------------------------


def test_retentionknob_defaults() -> None:
    assert STATIC_DEFAULTS["audit_retention_days"] == 0
    assert STATIC_DEFAULTS["audit_arguments_mode"] == "full"
    assert STATIC_DEFAULTS["approval_retention_days"] == 0
    assert STATIC_DEFAULTS["connection_event_retention_days"] == 0
    for key in (
        "audit_retention_days",
        "audit_arguments_mode",
        "approval_retention_days",
        "connection_event_retention_days",
    ):
        assert key in CONFIG_SPECS
    assert CONFIG_SPECS["audit_arguments_mode"].choices == ("full", "keys_hash")
    assert CONFIG_SPECS["audit_retention_days"].minimum == 0
    assert CONFIG_SPECS["approval_retention_days"].minimum == 0
    assert CONFIG_SPECS["connection_event_retention_days"].minimum == 0
