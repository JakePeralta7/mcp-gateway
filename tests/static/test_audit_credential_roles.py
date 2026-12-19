"""Service-free checks: per-role ClickHouse credentials + audit readiness.

T28a splits the single legacy ``clickhouse_user``/``clickhouse_password``
pair into bootstrap (schema DDL), writer (inserts + spool dedupe), and
reader (admin queries) identities. These tests pin:

* the resolution matrix (specific pair wins per role; legacy fallback per
  role independently; a named user never borrows the legacy password);
* secret registration for the new password keys;
* which identity each client-construction / query site actually uses, via
  a fake ``get_async_client`` factory that records credentials;
* preserved failure semantics (bootstrap/init failure still degrades and
  spools; a broken reader identity degrades only admin reads);
* the writer-side state verdict behind the /readyz audit leg.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import clickhouse_connect
import pytest

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.audit.clickhouse_schema import _COLUMN_DDL, _column_type
from mcp_gateway.config_registry import (
    SECRET_KEYS,
    STATIC_DEFAULTS,
    resolve_clickhouse_credentials,
)

LEGACY = ("legacy_user", "legacy_pass")
DISTINCT = {
    "bootstrap": ("boot_user", "boot_pass"),
    "writer": ("write_user", "write_pass"),
    "reader": ("read_user", "read_pass"),
}


def _settings(**overrides: object):
    from mcp_gateway.config import Settings

    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


# -- resolution matrix ---------------------------------------------------------


@pytest.mark.parametrize(
    ("specific", "expected"),
    [
        # Neither set: legacy pair, byte-identical to pre-T28a behaviour.
        (("", ""), LEGACY),
        # Specific pair wins as a pair.
        (("spec_user", "spec_pass"), ("spec_user", "spec_pass")),
        # Named user with an empty password: passwordless for that identity;
        # the legacy password is never borrowed for a different user.
        (("spec_user", ""), ("spec_user", "")),
        # Password-only: a rotation of the legacy identity's password.
        (("", "new_pass"), ("legacy_user", "new_pass")),
    ],
)
def test_resolve_clickhouse_credentials_matrix(
    specific: tuple[str, str], expected: tuple[str, str]
) -> None:
    assert (
        resolve_clickhouse_credentials(specific[0], specific[1], LEGACY[0], LEGACY[1]) == expected
    )


def test_resolve_with_no_credentials_anywhere_is_empty() -> None:
    assert resolve_clickhouse_credentials("", "", "", "") == ("", "")


def test_settings_resolution_per_role_independent() -> None:
    settings = _settings(
        clickhouse_user="legacy_user",
        clickhouse_password="legacy_pass",
        clickhouse_writer_user="write_user",
        clickhouse_writer_password="write_pass",
    )
    assert settings.clickhouse_credentials("writer") == DISTINCT["writer"]
    # Roles without a specific pair still resolve to the legacy pair.
    assert settings.clickhouse_credentials("bootstrap") == LEGACY
    assert settings.clickhouse_credentials("reader") == LEGACY


def test_settings_resolution_all_roles_specific() -> None:
    settings = _settings(
        clickhouse_user="legacy_user",
        clickhouse_password="legacy_pass",
        clickhouse_bootstrap_user="boot_user",
        clickhouse_bootstrap_password="boot_pass",
        clickhouse_writer_user="write_user",
        clickhouse_writer_password="write_pass",
        clickhouse_reader_user="read_user",
        clickhouse_reader_password="read_pass",
    )
    for role, expected in DISTINCT.items():
        assert settings.clickhouse_credentials(role) == expected


def test_settings_resolution_legacy_only_byte_identical() -> None:
    settings = _settings(clickhouse_user="legacy_user", clickhouse_password="legacy_pass")
    for role in DISTINCT:
        assert settings.clickhouse_credentials(role) == LEGACY


def test_settings_unknown_role_rejected() -> None:
    with pytest.raises(ValueError, match="unknown clickhouse role"):
        _settings().clickhouse_credentials("superuser")


# -- secret registration --------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "clickhouse_bootstrap_password",
        "clickhouse_writer_password",
        "clickhouse_reader_password",
    ],
)
def test_new_password_keys_are_registered_secrets(key: str) -> None:
    from mcp_gateway.config_registry import CONFIG_SPECS

    assert key in SECRET_KEYS
    assert CONFIG_SPECS[key].secret is True
    assert STATIC_DEFAULTS[key] == ""
    assert CONFIG_SPECS[key].default == ""


@pytest.mark.parametrize(
    "key",
    ["clickhouse_bootstrap_user", "clickhouse_writer_user", "clickhouse_reader_user"],
)
def test_new_user_keys_are_not_secrets(key: str) -> None:
    from mcp_gateway.config_registry import CONFIG_SPECS

    assert key not in SECRET_KEYS
    assert CONFIG_SPECS[key].secret is False


# -- fake factory seam -----------------------------------------------------------


def _expected_columns() -> dict[str, str]:
    return {name: _column_type(ddl) for name, ddl in _COLUMN_DDL.items()}


class _FakeResult:
    def __init__(self, rows: list | None = None, columns: list[str] | None = None) -> None:
        self.result_rows = rows or []
        self.column_names = columns or []


class _FakeClient:
    """Records every operation; serves a clean schema shape."""

    def __init__(self, username: str = "") -> None:
        self.username = username
        self.commands: list[str] = []
        self.queries: list[str] = []
        self.inserts: list[tuple[str, list]] = []
        self.existing_ids: list[str] = []

    async def command(self, sql: str, **_kwargs: object) -> None:
        self.commands.append(sql)

    async def query(self, sql: str, parameters: dict | None = None) -> _FakeResult:
        self.queries.append(sql)
        if "system.columns" in sql:
            return _FakeResult(list(_expected_columns().items()), ["name", "type"])
        if "SHOW CREATE" in sql:
            return _FakeResult([("CREATE TABLE audit_logs (...)",)], ["statement"])
        if "SELECT id FROM" in sql:
            return _FakeResult([(uid,) for uid in self.existing_ids], ["id"])
        return _FakeResult([("tool_call",)], ["operation"])

    async def insert(self, table: str, data: list, column_names: list | None = None) -> None:
        self.inserts.append((table, data))

    async def close(self) -> None:
        return None


def _install_factory(monkeypatch: pytest.MonkeyPatch):
    calls: list[dict] = []
    clients: list[_FakeClient] = []

    async def _fake_get_async_client(**kwargs: object) -> _FakeClient:
        calls.append(dict(kwargs))
        client = _FakeClient(str(kwargs.get("username", "")))
        clients.append(client)
        return client

    monkeypatch.setattr(clickhouse_connect, "get_async_client", _fake_get_async_client)
    return calls, clients


def _distinct_writer(tmp_path: Path) -> ClickHouseAuditWriter:
    return ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
        user=LEGACY[0],
        password=LEGACY[1],
        bootstrap_user=DISTINCT["bootstrap"][0],
        bootstrap_password=DISTINCT["bootstrap"][1],
        writer_user=DISTINCT["writer"][0],
        writer_password=DISTINCT["writer"][1],
        reader_user=DISTINCT["reader"][0],
        reader_password=DISTINCT["reader"][1],
    )


def test_writer_resolves_role_attributes(tmp_path: Path) -> None:
    writer = _distinct_writer(tmp_path)
    assert (writer._bootstrap_user, writer._bootstrap_password) == DISTINCT["bootstrap"]
    assert (writer._writer_user, writer._writer_password) == DISTINCT["writer"]
    assert (writer._reader_user, writer._reader_password) == DISTINCT["reader"]
    # Legacy-only construction resolves every role to the legacy pair.
    legacy = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "legacy.jsonl",
        user=LEGACY[0],
        password=LEGACY[1],
    )
    assert (legacy._bootstrap_user, legacy._bootstrap_password) == LEGACY
    assert (legacy._writer_user, legacy._writer_password) == LEGACY
    assert (legacy._reader_user, legacy._reader_password) == LEGACY


def test_role_assignment_at_client_seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls, clients = _install_factory(monkeypatch)
    writer = _distinct_writer(tmp_path)
    row_id = str(uuid.uuid4())

    async def main() -> None:
        await writer.init()
        # Bootstrap DDL ran during init; seed the dedupe answer on the
        # writer client, then exercise insert + dedupe + admin read.
        clients[2].existing_ids = [row_id]
        await writer.insert(
            actor_type="agent", actor_id="7", operation="tool_call", details={"tool": "echo"}
        )
        found = await writer._existing_ids([row_id])
        rows = await writer.query("SELECT operation FROM audit_logs")
        await writer.close()
        assert found == {row_id}
        assert rows == [{"operation": "tool_call"}]

    asyncio.run(main())

    # Factory order: unbound bootstrap, bound bootstrap, bound writer,
    # then the lazily created reader on first query.
    assert [call.get("username") for call in calls] == [
        "boot_user",
        "boot_user",
        "write_user",
        "read_user",
    ]
    assert calls[0]["password"] == "boot_pass"
    assert calls[2]["password"] == "write_pass"
    assert calls[3]["password"] == "read_pass"
    assert "database" not in calls[0]
    assert all(call["database"] == "gateway" for call in calls[1:])

    unbound_bootstrap, bound_bootstrap, writer_client, reader_client = clients
    # CREATE DATABASE on the unbound bootstrap client only.
    assert any("CREATE DATABASE" in cmd for cmd in unbound_bootstrap.commands)
    # Schema DDL (CREATE TABLE + TTL ALTER + system.columns) on the bound
    # bootstrap client only — never on writer/reader clients.
    assert any("CREATE TABLE" in cmd for cmd in bound_bootstrap.commands)
    assert any("MODIFY TTL" in cmd for cmd in bound_bootstrap.commands)
    assert any("system.columns" in q for q in bound_bootstrap.queries)
    assert not any("CREATE" in cmd for cmd in writer_client.commands)
    assert not any("CREATE" in cmd for cmd in reader_client.commands)
    # INSERTs and the spool-dedupe SELECT on the writer client only.
    assert len(writer_client.inserts) == 1
    assert writer_client.inserts[0][0] == "audit_logs"
    assert any("SELECT id FROM audit_logs" in q for q in writer_client.queries)
    assert bound_bootstrap.inserts == []
    # Admin SELECT on the reader client only.
    assert any("SELECT operation FROM audit_logs" in q for q in reader_client.queries)
    assert reader_client.inserts == []
    assert writer._reader_client is None  # closed/cleared at close()


def test_legacy_only_writer_uses_legacy_pair_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, clients = _install_factory(monkeypatch)
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
        user=LEGACY[0],
        password=LEGACY[1],
    )

    async def main() -> None:
        await writer.init()
        await writer.query("SELECT operation FROM audit_logs")
        await writer.close()

    asyncio.run(main())
    assert [call.get("username") for call in calls] == [LEGACY[0]] * 4
    assert [call.get("password") for call in calls] == [LEGACY[1]] * 4
    assert len(clients) == 4


def test_named_writer_user_never_borrows_legacy_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, _clients = _install_factory(monkeypatch)
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
        user=LEGACY[0],
        password=LEGACY[1],
        writer_user="write_user",
        writer_password="",
    )

    async def main() -> None:
        await writer.init()
        await writer.close()

    asyncio.run(main())
    writer_calls = [c for c in calls if c.get("username") == "write_user"]
    assert len(writer_calls) == 1
    assert "password" not in writer_calls[0]


def test_reader_failure_degrades_only_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls_clients = _install_factory(monkeypatch)
    _calls, clients = calls_clients
    writer = _distinct_writer(tmp_path)

    async def _reject_reader(**kwargs: object) -> _FakeClient:
        raise RuntimeError("reader credentials rejected")

    # One loop for the whole scenario: the writer's flusher/queue bind to
    # the running loop, so init + failed read + insert must share it.
    async def main() -> None:
        await writer.init()
        # Reader identity now rejected at creation time.
        monkeypatch.setattr(clickhouse_connect, "get_async_client", _reject_reader)
        with pytest.raises(RuntimeError, match="reader credentials rejected"):
            await writer.query("SELECT operation FROM audit_logs")
        # Writer state is untouched by a reader failure.
        assert writer.audit_readiness() == "ok"
        await writer.insert(actor_type="agent", actor_id="7", operation="tool_call", details={})
        assert len(clients[2].inserts) == 1
        await writer.close()

    asyncio.run(main())


def test_bootstrap_failure_still_degrades_and_spools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _always_down(**_kwargs: object) -> _FakeClient:
        raise RuntimeError("clickhouse unreachable")

    monkeypatch.setattr(clickhouse_connect, "get_async_client", _always_down)
    writer = _distinct_writer(tmp_path)

    async def main() -> None:
        await writer.init()  # never raises: fail-open contract preserved
        assert writer.audit_readiness() == "unavailable"
        await writer.insert(actor_type="agent", actor_id="7", operation="tool_call", details={})
        assert writer._spool.size() == 1
        await writer.close()

    asyncio.run(main())


def test_settings_wiring_threads_role_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The app-factory/CLI construction seam (_init_audit_writer) hands the
    # settings pairs to the writer, which resolves them per role.
    from mcp_gateway.app_factory import _init_audit_writer
    from mcp_gateway.config import settings

    monkeypatch.setattr(settings, "audit_spool_dir", str(tmp_path / "spool-dir"))
    monkeypatch.setattr(settings, "clickhouse_user", LEGACY[0])
    monkeypatch.setattr(settings, "clickhouse_password", LEGACY[1])
    monkeypatch.setattr(settings, "clickhouse_bootstrap_user", DISTINCT["bootstrap"][0])
    monkeypatch.setattr(settings, "clickhouse_bootstrap_password", DISTINCT["bootstrap"][1])
    monkeypatch.setattr(settings, "clickhouse_writer_user", DISTINCT["writer"][0])
    monkeypatch.setattr(settings, "clickhouse_writer_password", DISTINCT["writer"][1])
    monkeypatch.setattr(settings, "clickhouse_reader_user", DISTINCT["reader"][0])
    monkeypatch.setattr(settings, "clickhouse_reader_password", DISTINCT["reader"][1])

    writer = _init_audit_writer()
    assert (writer._bootstrap_user, writer._bootstrap_password) == DISTINCT["bootstrap"]
    assert (writer._writer_user, writer._writer_password) == DISTINCT["writer"]
    assert (writer._reader_user, writer._reader_password) == DISTINCT["reader"]


# -- audit_readiness verdicts -----------------------------------------------------


def _ready_writer(tmp_path: Path) -> ClickHouseAuditWriter:
    writer = _distinct_writer(tmp_path)
    writer._client = _FakeClient()  # type: ignore[assignment]
    writer._schema_ready = True
    return writer


def test_audit_readiness_healthy(tmp_path: Path) -> None:
    assert _ready_writer(tmp_path).audit_readiness() == "ok"


def test_audit_readiness_degraded_states(tmp_path: Path) -> None:
    writer = _ready_writer(tmp_path)
    writer._schema_ready = False
    assert writer.audit_readiness() == "unavailable"

    writer = _ready_writer(tmp_path)
    writer._client = None
    assert writer.audit_readiness() == "unavailable"

    writer = _ready_writer(tmp_path)
    writer._schema.blocking = True
    assert writer.audit_readiness() == "unavailable"

    writer = _ready_writer(tmp_path)
    writer._closed = True
    assert writer.audit_readiness() == "unavailable"


def test_audit_readiness_failure_stamp_until_success(tmp_path: Path) -> None:
    writer = _ready_writer(tmp_path)
    clock = [1000.0]
    writer._breaker.clock = lambda: clock[0]
    writer._breaker.stamp_failure()
    assert writer.audit_readiness() == "unavailable"
    # Breaker-window expiry alone must not restore ok: no successful
    # probe has cleared the failure stamp, so a sustained outage with no
    # write traffic stays unavailable instead of flapping ready.
    clock[0] += writer._breaker.window_seconds + 1
    assert writer.audit_readiness() == "unavailable"
    # A successful insert/probe clears the stamp and restores ok.
    writer._breaker.note_success()
    assert writer.audit_readiness() == "ok"
