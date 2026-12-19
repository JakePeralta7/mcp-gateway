"""Service-free checks for audit retention TTL, argument modes, spool perms.

Covers Task 11: the ClickHouse TTL DDL builder and its application at schema
ensure (fake client, following test_audit_guard_credentials.py), the
``keys_hash`` row shape at the normalize/build layer, spool file modes, and
the D7 config defaults (90-day retention everywhere, ``full`` arguments
pinned; explicit 0 remains the retain-forever opt-out).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.audit.clickhouse_schema import _ttl_ddl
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
    # D7: the 90-day default renders exactly this DDL; 0 stays the opt-out.
    assert _ttl_ddl(90) == "ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 90 DAY"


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
        from mcp_gateway.audit.clickhouse_schema import _COLUMN_DDL, _column_type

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


def test_schema_ensure_applies_90_day_ttl_at_d7_default(tmp_path: Path) -> None:
    writer, fake = _writer_with_fake_client(tmp_path, retention_days=90)
    asyncio.run(writer._ensure_schema())
    ttl_commands = [c for c in fake.commands if "MODIFY TTL" in c]
    assert ttl_commands == ["ALTER TABLE audit_logs MODIFY TTL ts + INTERVAL 90 DAY"]
    assert writer._schema_ready is True


def test_writer_constructor_defaults_to_90_days_and_full_mode(tmp_path: Path) -> None:
    # Direct construction (no settings wiring) must land on the D7 defaults.
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
    )
    assert writer._retention_days == 90
    assert writer._arguments_mode == "full"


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


# -- registry defaults (D7: 90-day retention, full arguments pinned) --------


def test_retentionknob_defaults() -> None:
    assert STATIC_DEFAULTS["audit_retention_days"] == 90
    assert STATIC_DEFAULTS["audit_arguments_mode"] == "full"
    assert STATIC_DEFAULTS["approval_retention_days"] == 90
    assert STATIC_DEFAULTS["connection_event_retention_days"] == 90
    assert CONFIG_SPECS["audit_retention_days"].default == 90
    assert CONFIG_SPECS["audit_arguments_mode"].default == "full"
    assert CONFIG_SPECS["approval_retention_days"].default == 90
    assert CONFIG_SPECS["connection_event_retention_days"].default == 90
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


# -- fresh-settings defaults (D7) ------------------------------------------------


def test_fresh_settings_defaults_are_90_days_and_full_arguments() -> None:
    from mcp_gateway.config import Settings

    fresh = Settings(_env_file=None)
    for key in (
        "audit_retention_days",
        "approval_retention_days",
        "connection_event_retention_days",
    ):
        assert getattr(fresh, key) == 90
    assert fresh.audit_arguments_mode == "full"


def test_audit_writer_receives_defaults_from_settings_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # End-to-end wiring without services: a fresh Settings snapshot (the D7
    # defaults) is what _init_audit_writer hands to the sink constructor.
    from mcp_gateway.app_factory import _init_audit_writer
    from mcp_gateway.config import Settings, settings

    fresh = Settings(_env_file=None)
    monkeypatch.setattr(settings, "audit_retention_days", fresh.audit_retention_days)
    monkeypatch.setattr(settings, "audit_arguments_mode", fresh.audit_arguments_mode)
    monkeypatch.setattr(settings, "audit_spool_dir", str(tmp_path / "spool-dir"))
    writer = _init_audit_writer()
    assert writer._retention_days == 90
    assert writer._arguments_mode == "full"


# -- Postgres sweep cutoff arithmetic -------------------------------------------


class _FakeScalars:
    def scalars(self) -> _FakeScalars:
        return self

    def all(self) -> list:
        return []


class _CapturingSession:
    """Records the executed statement; purges nothing."""

    def __init__(self) -> None:
        self.statement = None
        self.execute_calls = 0

    async def execute(self, statement):
        self.statement = statement
        self.execute_calls += 1
        return _FakeScalars()

    async def commit(self) -> None:
        return None


def _only_datetime_param(statement) -> datetime:
    datetimes = [
        value for value in statement.compile().params.values() if isinstance(value, datetime)
    ]
    assert len(datetimes) == 1
    return datetimes[0]


def test_sweep_cutoff_arithmetic_at_90_days_with_injected_now() -> None:
    from mcp_gateway.db.retention import (
        purge_decided_approval_arguments,
        purge_old_connection_events,
    )

    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    expected_cutoff = now - timedelta(days=90)

    approvals_db = _CapturingSession()
    purged = asyncio.run(
        purge_decided_approval_arguments(
            approvals_db,  # type: ignore[arg-type]
            retention_days=90,
            now=now,
        )
    )
    assert purged == 0
    assert _only_datetime_param(approvals_db.statement) == expected_cutoff

    events_db = _CapturingSession()
    deleted = asyncio.run(
        purge_old_connection_events(
            events_db,  # type: ignore[arg-type]
            retention_days=90,
            now=now,
        )
    )
    assert deleted == 0
    assert _only_datetime_param(events_db.statement) == expected_cutoff


def test_sweep_zero_retention_is_noop_and_never_queries() -> None:
    from mcp_gateway.db.retention import (
        purge_decided_approval_arguments,
        purge_old_connection_events,
    )

    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    for purge in (purge_decided_approval_arguments, purge_old_connection_events):
        db = _CapturingSession()
        assert asyncio.run(purge(db, retention_days=0, now=now)) == 0  # type: ignore[arg-type]
        assert db.execute_calls == 0
        assert db.statement is None


# -- ConfigStore seeding: fresh store seeds 90, persisted 0 survives ------------


class _SeedResult:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def scalars(self) -> _SeedResult:
        return self

    def all(self) -> list:
        return list(self._rows)


class _FakeSeedSession:
    """Minimal session stand-in covering ConfigStore._seed_if_empty."""

    def __init__(self, *, config_rows: dict, state=None) -> None:
        self.config_rows = dict(config_rows)
        self.secret_keys: set[str] = set()
        self.state = state
        self.added_config_keys: list[str] = []
        self.committed = False

    async def __aenter__(self) -> _FakeSeedSession:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def get(self, model, key):
        from mcp_gateway.db.models import ConfigState

        if model is ConfigState:
            return self.state
        return None

    async def execute(self, statement):
        text = str(statement)
        if "app_secrets" in text:
            return _SeedResult(sorted(self.secret_keys))
        if "app_config" in text:
            return _SeedResult(sorted(self.config_rows))
        return _SeedResult([])

    def add(self, obj: object) -> None:
        from mcp_gateway.db.models import AppConfig, AppSecret, ConfigState

        if isinstance(obj, AppConfig):
            self.config_rows[obj.key] = obj.value
            self.added_config_keys.append(obj.key)
        elif isinstance(obj, AppSecret):
            self.secret_keys.add(obj.key)
        elif isinstance(obj, ConfigState):
            self.state = obj

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        return None


def _run_seed(session: _FakeSeedSession) -> None:
    from mcp_gateway.config_store import ConfigStore
    from mcp_gateway.secrets import generate_master_key

    store = ConfigStore(generate_master_key())
    asyncio.run(store._seed_if_empty(lambda: session))  # type: ignore[arg-type]


def _clear_legacy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [n for n in os.environ if n.startswith("GATEWAY_")]:
        monkeypatch.delenv(name)


def test_fresh_store_seeds_90_day_retention_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_legacy_env(monkeypatch)
    session = _FakeSeedSession(config_rows={})
    _run_seed(session)
    assert session.config_rows["audit_retention_days"] == 90
    assert session.config_rows["approval_retention_days"] == 90
    assert session.config_rows["connection_event_retention_days"] == 90
    assert session.config_rows["audit_arguments_mode"] == "full"
    # T68c finite caps seed on fresh installs too.
    assert session.config_rows["audit_spool_max_mb"] == 100
    assert session.config_rows["catalog_revision_retention"] == 5


def test_persisted_zero_retention_is_not_overwritten_by_seeding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An existing deployment that persisted the old 0 default keeps it: the
    # seeding guard (key already present means skip) never rewrites the row.
    # Adopting 90 is a separate explicit operator/settings change.
    from mcp_gateway.db.models import ConfigState
    from mcp_gateway.db.revisioned import STATE_ID

    _clear_legacy_env(monkeypatch)
    persisted = {key: spec.default for key, spec in CONFIG_SPECS.items() if not spec.secret}
    for key in (
        "audit_retention_days",
        "approval_retention_days",
        "connection_event_retention_days",
    ):
        persisted[key] = 0
    session = _FakeSeedSession(
        config_rows=persisted,
        state=ConfigState(id=STATE_ID, revision=1),
    )
    _run_seed(session)
    assert session.config_rows["audit_retention_days"] == 0
    assert session.config_rows["approval_retention_days"] == 0
    assert session.config_rows["connection_event_retention_days"] == 0
    assert "audit_retention_days" not in session.added_config_keys
    assert "approval_retention_days" not in session.added_config_keys
    assert "connection_event_retention_days" not in session.added_config_keys


def test_persisted_unbounded_spool_survives_but_missing_catalog_key_seeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # T68c adoption asymmetry: an existing install persisted
    # ``audit_spool_max_mb=0`` (unbounded) and keeps it until an operator
    # adopts the finite default, while the new ``catalog_revision_retention``
    # key has no persisted row yet, so seeding inserts the code default (5).
    from mcp_gateway.db.models import ConfigState
    from mcp_gateway.db.revisioned import STATE_ID

    _clear_legacy_env(monkeypatch)
    persisted = {key: spec.default for key, spec in CONFIG_SPECS.items() if not spec.secret}
    persisted["audit_spool_max_mb"] = 0
    del persisted["catalog_revision_retention"]
    session = _FakeSeedSession(
        config_rows=persisted,
        state=ConfigState(id=STATE_ID, revision=1),
    )
    _run_seed(session)
    assert session.config_rows["audit_spool_max_mb"] == 0
    assert "audit_spool_max_mb" not in session.added_config_keys
    assert session.config_rows["catalog_revision_retention"] == 5
    assert "catalog_revision_retention" in session.added_config_keys
