"""Backup producer tests: pg_dump stub for unit paths, real PG when gated.

Unit tests stub subprocess pg_dump (answering --version and writing known
bytes to the -f path the producer passes) and stub the manifest facts read.
The integration test runs the real pg_dump/pg_restore pair when
GATEWAY_TEST_DATABASE_URL is set and both binaries are on PATH; otherwise
it skips. It runs in no CI job: the static job (.github/workflows/backend.yml)
runs tests/static without that env var, and the migrations job sets the env
but runs only tests/e2e/test_migrations.py and installs no pg_dump client.
The scratch restore drill is the only real-Postgres proof today.
"""

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import pytest
import quoin_backup
from quoin_devtools.pytest_helpers import destructive_database_guard
from quoin_devtools.testing import normalize_postgres_url, quote_identifier

from app import __version__
from app import backup as backup_mod
from app.backup import BackupError, create_backup, main, resolve_output_dir

_TEST_DATABASE_URL_ENV = "GATEWAY_TEST_DATABASE_URL"
_TEST_ALLOW_DESTRUCTIVE_ENV = "GATEWAY_TEST_ALLOW_DESTRUCTIVE"
_NOW = datetime(2026, 12, 15, 1, 2, 3, 456789, tzinfo=UTC)
_DB_PASSWORD = "p@ss:w/rd!sentinel"
_MASTER_KEY_SENTINEL = "MASTER-KEY-SENTINEL-DO-NOT-LEAK"
_CONFIG_SECRET_SENTINEL = "CONFIG-SECRET-SENTINEL-DO-NOT-LEAK"
_PAYLOAD = b"PGDMP-stub-dump-bytes"
_STAMP = "0007_test_head"
_SERVER_VERSION_NUM = 190004


def _database_url() -> str:
    return (
        "postgresql+asyncpg://backupuser:"
        + quote(_DB_PASSWORD, safe="")
        + "@db.invalid:5544/gwtest"
    )


def _install_stub_pg_dump(
    monkeypatch, *, fail: bool = False, stderr_text: str | None = None, version_major: int = 19
) -> dict:
    """Stub pg_dump: records argv/env; --version reports version_major;
    dump mode writes the payload (or junk + failure) to the -f path."""
    captured: dict = {"calls": []}

    def fake_run(argv, env=None, capture_output=None, text=None, check=None, stdin=None):  # noqa: A002
        captured["calls"].append({"argv": list(argv), "env": dict(env or {})})
        if len(argv) > 1 and argv[1] == "--version":
            return subprocess.CompletedProcess(
                argv, 0, stdout=f"pg_dump (PostgreSQL) {version_major}.1\n", stderr=""
            )
        captured["argv"] = list(argv)
        captured["env"] = dict(env or {})
        target = Path(argv[argv.index("-f") + 1])
        target.write_bytes(b"PARTIAL-JUNK" if fail else _PAYLOAD)
        return subprocess.CompletedProcess(
            argv,
            1 if fail else 0,
            stdout="",
            stderr=(stderr_text if stderr_text is not None else "stub pg_dump exploded")
            if fail
            else "",
        )

    # quoin-backup owns discovery; the host still owns the runner/env policy.
    monkeypatch.setattr(quoin_backup.discovery.shutil, "which", lambda _name: "/fake/pg_dump")
    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    return captured


def _stub_facts(monkeypatch, *, stamp: str = _STAMP, server_version_num: int = _SERVER_VERSION_NUM):
    monkeypatch.setattr(
        backup_mod,
        "_read_database_facts",
        lambda _url, **_kw: (stamp, server_version_num),
    )


def _run_producer(tmp_path: Path, out_dir: Path | None = None):
    return create_backup(
        out_dir if out_dir is not None else tmp_path / "out",
        pg_dump_bin="pg_dump",
        now=_NOW,
        database_url=_database_url(),
    )


def test_success_manifest_hash_password_plumbing_and_custody_names(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    monkeypatch.setenv("SOME_CONFIG_SECRET", _CONFIG_SECRET_SENTINEL)
    result = _run_producer(tmp_path)

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    dump_path = result.manifest_path.parent / result.dump_file_name
    assert manifest["format_version"] == 1
    assert manifest["app_version"] == __version__
    assert manifest["created_at"] == "2026-12-15T01:02:03.456789Z"
    assert manifest["method"] == "pg_dump -Fc (custom format)"
    assert manifest["database"]["name"] == "gwtest"
    assert manifest["database"]["alembic_version"] == _STAMP
    assert manifest["database"]["server_version_num"] == _SERVER_VERSION_NUM
    assert manifest["database"]["pg_dump_major"] == 19
    assert manifest["dump"]["file"] == result.dump_file_name
    # Manifest hash is over the final published bytes.
    assert manifest["dump"]["sha256"] == hashlib.sha256(dump_path.read_bytes()).hexdigest()
    assert manifest["dump"]["sha256"] == hashlib.sha256(_PAYLOAD).hexdigest()
    assert manifest["dump"]["size_bytes"] == len(_PAYLOAD)
    assert result.sha256 == manifest["dump"]["sha256"]
    custody_names = [item["name"] for item in manifest["separate_custody"]]
    assert "MCP_GATEWAY_MASTER_KEY" in custody_names
    assert "MCP_GATEWAY_DATABASE_URL" in custody_names
    excluded = {item["name"]: item for item in manifest["excluded_filesystem_state"]}
    assert any("spool" in name for name in excluded)
    assert manifest["clickhouse"]["in_dump"] is False
    assert dump_path.read_bytes() == _PAYLOAD


def test_password_not_in_argv_and_secrets_absent_from_all_outputs(tmp_path, monkeypatch):
    captured = _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    monkeypatch.setenv("SOME_CONFIG_SECRET", _CONFIG_SECRET_SENTINEL)
    result = _run_producer(tmp_path)

    argv = captured["argv"]
    assert all(_DB_PASSWORD not in arg for arg in argv)
    assert all(quote(_DB_PASSWORD, safe="") not in arg for arg in argv)
    assert captured["env"]["PGPASSWORD"] == _DB_PASSWORD
    assert "-Fc" in argv
    for path in result.manifest_path.parent.iterdir():
        blob = path.read_bytes()
        assert _DB_PASSWORD.encode() not in blob, path.name
        assert quote(_DB_PASSWORD, safe="").encode() not in blob, path.name
        assert _CONFIG_SECRET_SENTINEL.encode() not in blob, path.name
        assert _MASTER_KEY_SENTINEL.encode() not in blob, path.name


def test_pg_dump_subprocess_env_scrubs_bootstrap_secrets(tmp_path, monkeypatch):
    captured = _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    monkeypatch.setenv("MCP_GATEWAY_DATABASE_URL", _database_url())
    monkeypatch.setenv("MCP_GATEWAY_MASTER_KEY", _MASTER_KEY_SENTINEL)
    monkeypatch.setenv("MCP_GATEWAY_NEW_MASTER_KEY", "NEW-MASTER-KEY-SENTINEL-DO-NOT-LEAK")
    monkeypatch.setenv("PGSSLMODE", "disable")

    result = create_backup(tmp_path / "out", pg_dump_bin="pg_dump", now=_NOW)

    assert result.manifest_path.is_file()
    assert len(captured["calls"]) == 2  # --version probe + dump run
    for call in captured["calls"]:
        env = call["env"]
        assert "MCP_GATEWAY_DATABASE_URL" not in env
        assert "MCP_GATEWAY_MASTER_KEY" not in env
        assert "MCP_GATEWAY_NEW_MASTER_KEY" not in env
        for key, value in env.items():
            assert _MASTER_KEY_SENTINEL not in value
            assert _MASTER_KEY_SENTINEL not in key
            if key != "PGPASSWORD":
                assert _DB_PASSWORD not in value
        # Intentionally-set PG* env is preserved.
        assert env.get("PGSSLMODE") == "disable"
    assert captured["env"]["PGPASSWORD"] == _DB_PASSWORD


def test_bootstrap_master_key_value_never_copied(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    monkeypatch.setenv("MCP_GATEWAY_DATABASE_URL", _database_url())
    monkeypatch.setenv("MCP_GATEWAY_MASTER_KEY", _MASTER_KEY_SENTINEL)
    result = create_backup(tmp_path / "out", pg_dump_bin="pg_dump", now=_NOW)

    manifest_bytes = result.manifest_path.read_bytes()
    dump_bytes = (result.manifest_path.parent / result.dump_file_name).read_bytes()
    assert _MASTER_KEY_SENTINEL.encode() not in manifest_bytes
    assert _MASTER_KEY_SENTINEL.encode() not in dump_bytes
    # Recorded by NAME only (the pair rule), never by value.
    assert b"MCP_GATEWAY_MASTER_KEY" in manifest_bytes


def test_missing_database_url_env_is_names_only(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    monkeypatch.delenv("MCP_GATEWAY_DATABASE_URL", raising=False)
    monkeypatch.setenv("MCP_GATEWAY_MASTER_KEY", _MASTER_KEY_SENTINEL)
    with pytest.raises(BackupError, match="MCP_GATEWAY_DATABASE_URL") as excinfo:
        create_backup(tmp_path / "out", pg_dump_bin="pg_dump", now=_NOW)
    message = str(excinfo.value)
    assert _DB_PASSWORD not in message
    assert _MASTER_KEY_SENTINEL not in message


def test_pg_dump_failure_redacts_password_forms_and_leaves_no_set(tmp_path, monkeypatch):
    quoted = quote(_DB_PASSWORD, safe="")
    _install_stub_pg_dump(
        monkeypatch,
        fail=True,
        stderr_text=f"boom raw={_DB_PASSWORD} quoted={quoted} url=postgresql://u:{quoted}@h/db",
    )
    _stub_facts(monkeypatch)
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="pg_dump failed with exit code 1") as excinfo:
        _run_producer(tmp_path, out_dir)
    message = str(excinfo.value)
    assert _DB_PASSWORD not in message
    assert quoted not in message
    assert "boom raw=***" in message
    assert list(out_dir.iterdir()) == []


def test_major_version_mismatch_fails_before_output_creation(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch, version_major=18)
    _stub_facts(monkeypatch, server_version_num=190004)
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="cannot dump server major 19"):
        _run_producer(tmp_path, out_dir)
    assert not out_dir.exists()


def test_missing_binary_clear_error_and_cli_exit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(quoin_backup.discovery.shutil, "which", lambda _name: None)
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="pg_dump binary not found"):
        create_backup(out_dir, pg_dump_bin="pg_dump", database_url=_database_url())
    assert not out_dir.exists()

    rc = main(["--output-dir", str(tmp_path / "cli-out"), "--pg-dump-bin", "pg_dump"])
    assert rc == 1
    assert "pg_dump binary not found" in capsys.readouterr().err


def test_rerun_same_timestamp_never_clobbers(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    first = _run_producer(tmp_path)
    first_manifest_text = first.manifest_path.read_text(encoding="utf-8")
    second = _run_producer(tmp_path)

    assert second.manifest_path != first.manifest_path
    assert second.dump_file_name != first.dump_file_name
    assert first.manifest_path.read_text(encoding="utf-8") == first_manifest_text
    out_dir = first.manifest_path.parent
    assert len(list(out_dir.glob("*-manifest.json"))) == 2
    assert len(list(out_dir.glob("*.dump"))) == 2


def test_stamp_precondition_fails_closed_before_output_creation(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)

    def _bad_facts(_url, **_kw):
        raise BackupError("expected exactly one alembic_version stamp, found 0")

    monkeypatch.setattr(backup_mod, "_read_database_facts", _bad_facts)
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="exactly one alembic_version stamp"):
        _run_producer(tmp_path, out_dir)
    assert not out_dir.exists()


def test_cli_backup_subcommand_success(tmp_path, monkeypatch, capsys):
    _install_stub_pg_dump(monkeypatch)
    _stub_facts(monkeypatch)
    # The cli subcommand passes no database_url, so the producer reads the
    # DSN from MCP_GATEWAY_DATABASE_URL. app.config also validates the
    # master key at import because cli.py imports config.
    import base64

    test_key = base64.b64encode(b"0" * 32).decode("ascii")
    monkeypatch.setenv("MCP_GATEWAY_DATABASE_URL", _database_url())
    monkeypatch.setenv("MCP_GATEWAY_MASTER_KEY", test_key)

    from app.cli import main as cli_main

    out_dir = tmp_path / "cli-out"
    rc = cli_main(["backup", "--output-dir", str(out_dir)])
    assert rc == 0
    assert "Backup complete" in capsys.readouterr().out
    assert list(out_dir.glob("*-manifest.json"))


def test_resolve_output_dir_precedence(tmp_path, monkeypatch):
    explicit = tmp_path / "explicit"
    monkeypatch.setenv("GATEWAY_BACKUP_DIR", str(tmp_path / "from-env"))
    assert resolve_output_dir(explicit) == explicit
    assert resolve_output_dir(None) == tmp_path / "from-env"
    monkeypatch.delenv("GATEWAY_BACKUP_DIR")
    monkeypatch.chdir(tmp_path)
    assert resolve_output_dir(None) == tmp_path / "data" / "backups"


def _pg_env_url() -> str | None:
    raw = os.environ.get(_TEST_DATABASE_URL_ENV, "").strip()
    return raw or None


def _guarded_pg_base_url() -> str:
    raw = _pg_env_url()
    assert raw is not None
    guarded = destructive_database_guard(
        raw,
        override_env=_TEST_ALLOW_DESTRUCTIVE_ENV,
        match="endswith",
        error_context=(
            "the real-PG backup test creates and drops scratch databases on this server"
        ),
    )
    return normalize_postgres_url(
        guarded,
        driver="asyncpg",
        replace_driver=True,
        label=_TEST_DATABASE_URL_ENV,
    )


@pytest.mark.skipif(
    not _pg_env_url() or shutil.which("pg_dump") is None or shutil.which("pg_restore") is None,
    reason=(
        "real-PG backup test needs GATEWAY_TEST_DATABASE_URL and pg_dump/pg_restore "
        "on PATH (runs in no CI job; scratch drill is the real-PG proof)"
    ),
)
def test_real_postgres_dump_restore_round_trip(tmp_path):
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine

    from app import secrets as secret_crypto
    from app.db import migrate as db_migrate
    from app.db.models import AppSecret, Mcp, Workspace
    from app.mcps.env_secrets import ENCRYPTED_ENV_KEY

    base_url = make_url(_guarded_pg_base_url())
    suffix = uuid.uuid4().hex[:8]
    src_db = f"gw_bk_src_{suffix}"
    dst_db = f"gw_bk_dst_{suffix}"
    master_key = secret_crypto.generate_master_key()
    plain_secret = "round-trip-secret-value"
    plain_env = "round-trip-env-value"

    def _url_for(database: str) -> str:
        return base_url.set(database=database).render_as_string(hide_password=False)

    admin_url = _url_for("postgres")
    src_url = _url_for(src_db)
    dst_url = _url_for(dst_db)
    pg_password = base_url.password or ""

    async def _setup() -> None:
        admin = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with admin.connect() as conn:
                await conn.execute(text(f"CREATE DATABASE {quote_identifier(src_db)}"))
                await conn.execute(text(f"CREATE DATABASE {quote_identifier(dst_db)}"))
        finally:
            await admin.dispose()
        src_engine = create_async_engine(src_url)
        try:
            await db_migrate.init_schema(src_engine)
            async with src_engine.begin() as conn:
                await conn.execute(
                    Workspace.__table__.insert().values(
                        name="default", slug="default", description="Drill workspace"
                    )
                )
                ws_id = (
                    await conn.execute(text("SELECT id FROM workspaces WHERE slug = 'default'"))
                ).scalar_one()
                await conn.execute(
                    Mcp.__table__.insert().values(
                        workspace_id=ws_id,
                        name="drill-mcp",
                        transport="stdio",
                        container_json={},
                        env={
                            "PLAIN": "visible",
                            "TOKEN": {
                                ENCRYPTED_ENV_KEY: secret_crypto.encrypt(plain_env, master_key)
                            },
                        },
                        catalog_key="everything",
                        enabled=False,
                    )
                )
                await conn.execute(
                    AppSecret.__table__.insert().values(
                        key="csrf_secret",
                        ciphertext=secret_crypto.encrypt(plain_secret, master_key),
                        hint=secret_crypto.hint_for(plain_secret),
                    )
                )
        finally:
            await src_engine.dispose()

    async def _teardown() -> None:
        admin = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with admin.connect() as conn:
                await conn.execute(
                    text(f"DROP DATABASE IF EXISTS {quote_identifier(src_db)} WITH (FORCE)")
                )
                await conn.execute(
                    text(f"DROP DATABASE IF EXISTS {quote_identifier(dst_db)} WITH (FORCE)")
                )
        finally:
            await admin.dispose()

    async def _verify() -> None:
        dst_engine = create_async_engine(dst_url)
        try:
            async with dst_engine.connect() as conn:
                stamp = (
                    await conn.execute(text("SELECT version_num FROM alembic_version"))
                ).scalar_one()
                manifest = json.loads((result.manifest_path).read_text(encoding="utf-8"))
                assert stamp == manifest["database"]["alembic_version"]
                joined = (
                    await conn.execute(
                        text(
                            "SELECT count(*) FROM mcps m JOIN workspaces w "
                            "ON w.id = m.workspace_id WHERE w.slug = 'default'"
                        )
                    )
                ).scalar_one()
                assert joined == 1
                row = (
                    await conn.execute(
                        text("SELECT ciphertext FROM app_secrets WHERE key = 'csrf_secret'")
                    )
                ).scalar_one()
                assert secret_crypto.decrypt(str(row), master_key) == plain_secret
                with pytest.raises(secret_crypto.SecretsError):
                    secret_crypto.decrypt(str(row), secret_crypto.generate_master_key())
                env_row = (
                    await conn.execute(text("SELECT env FROM mcps WHERE name = 'drill-mcp'"))
                ).scalar_one()
                blob = env_row["TOKEN"][ENCRYPTED_ENV_KEY]
                assert secret_crypto.decrypt(str(blob), master_key) == plain_env
        finally:
            await dst_engine.dispose()

    asyncio.run(_setup())
    try:
        result = create_backup(
            tmp_path / "out",
            pg_dump_bin=shutil.which("pg_dump"),
            database_url=src_url,
        )
        dump_path = result.manifest_path.parent / result.dump_file_name
        env = dict(os.environ)
        if pg_password:
            env["PGPASSWORD"] = pg_password
        restore = subprocess.run(
            [
                shutil.which("pg_restore") or "pg_restore",
                "-h",
                base_url.host or "127.0.0.1",
                "-p",
                str(base_url.port or 5432),
                "-U",
                base_url.username or "",
                "-d",
                dst_db,
                "--no-owner",
                str(dump_path),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert restore.returncode == 0, restore.stderr
        asyncio.run(_verify())
    finally:
        asyncio.run(_teardown())
