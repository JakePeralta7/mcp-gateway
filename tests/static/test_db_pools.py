"""Explicit pool budget: engine kwargs from Settings, per-role statement_timeout,
and the documented arithmetic against Postgres max_connections (compose + docs).

Unit cases build engines that never connect (the URLs are inert) and capture the
creation kwargs, because pool internals have no public getters and a live
current_setting check cannot detect an omitted startup parameter when the
server defaults to 0. Service-free: lives in tests/static/.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.pool import NullPool, QueuePool

from mcp_gateway.config import Settings
from mcp_gateway.db import session as db_session_module
from mcp_gateway.db.revisioned import REVISIONED_RESOURCES

REPO_ROOT = Path(__file__).resolve().parents[2]
# Never dialled: engine construction is lazy, so unit cases need no server.
UNUSED_URL = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway_unused"
# One dedicated NullPool LISTEN engine per revisioned resource (config, catalog,
# skill_catalog) plus the HITL approval notifier and the grant-cache notifier.
LISTEN_ENGINES_PER_REPLICA = len(REVISIONED_RESOURCES) + 2
# Startup-only transient migration connections: advisory-lock connection plus
# upgrade connection on the NullPool migration engine (db/migrate.init_schema).
MIGRATION_TRANSIENT_PER_REPLICA = 2


@contextmanager
def _preserved_global_engine() -> Iterator[None]:
    original_engine = db_session_module.engine
    original_factory = db_session_module.session_factory
    original_values = db_session_module._engine_pool_values
    try:
        yield
    finally:
        db_session_module.engine = original_engine
        db_session_module.session_factory = original_factory
        db_session_module._engine_pool_values = original_values


def _capture_create_kwargs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}
    real_create = db_session_module.create_async_engine

    def recording_create_async_engine(*args: Any, **kwargs: Any) -> Any:
        captured.clear()
        captured.update(kwargs)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(db_session_module, "create_async_engine", recording_create_async_engine)
    return captured


def _assert_pool(engine: Any, *, size: int, overflow: int, timeout: int, recycle: int) -> None:
    pool = cast(QueuePool, engine.pool)
    attrs = vars(pool)
    assert pool.size() == size
    assert attrs["_max_overflow"] == overflow
    assert attrs["_timeout"] == timeout
    assert attrs["_recycle"] == recycle
    assert attrs["_pre_ping"] is True


def test_configure_engine_passes_explicit_pool_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _capture_create_kwargs(monkeypatch)
    monkeypatch.setattr("mcp_gateway.config.settings.db_pool_size", 7)
    monkeypatch.setattr("mcp_gateway.config.settings.db_max_overflow", 3)
    monkeypatch.setattr("mcp_gateway.config.settings.db_pool_recycle_seconds", 111)
    monkeypatch.setattr("mcp_gateway.config.settings.db_pool_timeout_seconds", 9)
    monkeypatch.setattr("mcp_gateway.config.settings.db_statement_timeout_ms", 2222)
    with _preserved_global_engine():
        db_session_module.configure_engine(UNUSED_URL)
        assert captured["pool_size"] == 7
        assert captured["max_overflow"] == 3
        assert captured["pool_recycle"] == 111
        assert captured["pool_timeout"] == 9
        assert captured["pool_pre_ping"] is True
        assert captured["connect_args"] == {"server_settings": {"statement_timeout": "2222"}}
        _assert_pool(db_session_module.engine, size=7, overflow=3, timeout=9, recycle=111)


def test_configure_engine_defaults_are_the_documented_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_create_kwargs(monkeypatch)
    settings = Settings(_env_file=None)
    with _preserved_global_engine():
        db_session_module.configure_engine(UNUSED_URL)
        assert captured["pool_size"] == settings.db_pool_size == 5
        assert captured["max_overflow"] == settings.db_max_overflow == 5
        assert captured["pool_recycle"] == settings.db_pool_recycle_seconds == 3600
        assert captured["pool_timeout"] == settings.db_pool_timeout_seconds == 30
        assert captured["connect_args"] == {"server_settings": {"statement_timeout": "60000"}}


def test_statement_timeout_zero_is_transmitted_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ms=0 must still send server_settings statement_timeout="0". Omitting the
    # startup parameter would inherit any server-global statement_timeout
    # (postgresql.conf / ALTER SYSTEM) and silently re-enable it.
    captured = _capture_create_kwargs(monkeypatch)
    monkeypatch.setattr("mcp_gateway.config.settings.db_statement_timeout_ms", 0)
    with _preserved_global_engine():
        db_session_module.configure_engine(UNUSED_URL)
        assert captured["connect_args"] == {"server_settings": {"statement_timeout": "0"}}


def test_listen_and_migration_engines_transmit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _capture_create_kwargs(monkeypatch)
    listen = db_session_module.make_listen_engine(UNUSED_URL)
    assert listen is not None
    assert captured["poolclass"] is NullPool
    assert captured["pool_pre_ping"] is True
    assert captured["connect_args"] == {"server_settings": {"statement_timeout": "0"}}

    captured.clear()
    migration = db_session_module.make_migration_engine(UNUSED_URL)
    assert migration is not None
    assert captured["poolclass"] is NullPool
    assert captured["pool_pre_ping"] is True
    assert captured["connect_args"] == {"server_settings": {"statement_timeout": "0"}}

    # Fake engines without a URL keep the documented None fallback.
    assert db_session_module.make_listen_engine(SimpleNamespace()) is None
    assert db_session_module.make_migration_engine(SimpleNamespace()) is None


def test_pool_reconfigure_pending_tracks_new_knobs(monkeypatch: pytest.MonkeyPatch) -> None:
    with _preserved_global_engine():
        db_session_module.configure_engine(UNUSED_URL)
        assert db_session_module.pool_reconfigure_pending() is False
        monkeypatch.setattr("mcp_gateway.config.settings.db_statement_timeout_ms", 1)
        assert db_session_module.pool_reconfigure_pending() is True
        monkeypatch.setattr("mcp_gateway.config.settings.db_statement_timeout_ms", 60000)
        assert db_session_module.pool_reconfigure_pending() is False
        monkeypatch.setattr("mcp_gateway.config.settings.db_pool_timeout_seconds", 31)
        assert db_session_module.pool_reconfigure_pending() is True


async def test_init_schema_runs_on_the_migration_role_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The migration role must be the dedicated statement_timeout=0 engine
    # (derived from the caller engine), disposed after the run, so the main
    # pool timeout can never cancel DDL or the advisory-lock wait.
    from mcp_gateway.db.migrate import init_schema

    seen: list[object] = []

    class _FakeConn:
        async def __aenter__(self) -> Any:
            raise RuntimeError("stop after wiring")

        async def __aexit__(self, *exc: Any) -> None:
            return None

    class _FakeMigrationEngine:
        disposed = False

        def connect(self) -> _FakeConn:
            return _FakeConn()

        async def dispose(self) -> None:
            self.disposed = True

    fake = _FakeMigrationEngine()

    def recording_make_migration_engine(source: object) -> _FakeMigrationEngine:
        seen.append(source)
        return fake

    monkeypatch.setattr(db_session_module, "make_migration_engine", recording_make_migration_engine)
    caller_engine = SimpleNamespace(url=UNUSED_URL)
    with pytest.raises(RuntimeError, match="stop after wiring"):
        await init_schema(caller_engine)  # type: ignore[arg-type]
    assert seen == [caller_engine]
    assert fake.disposed is True


def test_documented_budget_matches_code_and_compose() -> None:
    compose = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    match = re.search(r"max_connections=(\d+)", compose)
    assert match is not None, "compose.yaml must set max_connections explicitly"
    max_connections = int(match.group(1))

    settings = Settings(_env_file=None)
    # Steady state per replica: main pool + one held connection per LISTEN
    # engine. The documented bound also counts the 2 startup-transient
    # migration connections as if simultaneous (conservative).
    steady_per_replica = (
        settings.db_pool_size + settings.db_max_overflow + LISTEN_ENGINES_PER_REPLICA
    )
    assert steady_per_replica == 15
    per_replica_bound = steady_per_replica + MIGRATION_TRANSIENT_PER_REPLICA

    doc = (REPO_ROOT / "docs" / "content" / "operations" / "database.md").read_text(
        encoding="utf-8"
    )
    assert str(max_connections) in doc
    # Fresh-volume caveat + ALTER SYSTEM adoption path must stay documented.
    assert "ALTER SYSTEM SET max_connections = " + str(max_connections) in doc
    for replicas in (1, 2, 4, 8):
        worst_case = replicas * per_replica_bound
        assert worst_case <= 0.7 * max_connections
        assert re.search(rf"\|\s*{worst_case}\s*\|", doc), (
            f"database.md budget table is missing the {replicas}-replica worst case {worst_case}"
        )


def test_engine_kwargs_helper_owns_the_pool_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    # One helper feeds the main, LISTEN and migration engines (EAB-7): sizing
    # only on the default QueuePool, statement_timeout only when transmitted.
    monkeypatch.setattr("mcp_gateway.config.settings.db_pool_size", 7)
    monkeypatch.setattr("mcp_gateway.config.settings.db_max_overflow", 3)
    monkeypatch.setattr("mcp_gateway.config.settings.db_pool_recycle_seconds", 111)
    monkeypatch.setattr("mcp_gateway.config.settings.db_pool_timeout_seconds", 9)
    monkeypatch.setattr("mcp_gateway.config.settings.db_statement_timeout_ms", 2222)

    main = db_session_module.engine_kwargs(UNUSED_URL)
    assert (main["pool_size"], main["max_overflow"]) == (7, 3)
    assert (main["pool_recycle"], main["pool_timeout"]) == (111, 9)
    assert main["connect_args"] == {"server_settings": {"statement_timeout": "2222"}}

    listen = db_session_module.engine_kwargs(
        UNUSED_URL, poolclass=NullPool, statement_timeout_ms=0
    )
    assert listen["poolclass"] is NullPool
    assert "pool_size" not in listen
    assert listen["connect_args"] == {"server_settings": {"statement_timeout": "0"}}

    # An explicit poolclass without a requested timeout keeps the old test
    # shape (no connect_args).
    assert "connect_args" not in db_session_module.engine_kwargs(UNUSED_URL, poolclass=NullPool)

    # Non-Postgres URLs reject server_settings and pool sizing.
    assert db_session_module.engine_kwargs("sqlite+aiosqlite://") == {
        "echo": False,
        "poolclass": None,
        "pool_pre_ping": True,
    }
