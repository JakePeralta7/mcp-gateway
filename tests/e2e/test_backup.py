"""Real-PostgreSQL backup/restore round-trip integration test.

Runs the backup producer against a real migrated schema, restores the
``pg_dump -Fc`` set with ``pg_restore`` into a second scratch database, and
verifies the manifest hash, Alembic stamp, joined rows and encrypted
secrets/env values. The dedicated CI ``backup-restore`` job provisions a
digest-pinned PostgreSQL service and installs matching-major client tools.
Prerequisites are fail-closed here: missing tools or the test DSN fail the
test loudly instead of skipping.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from quoin_devtools.pytest_helpers import destructive_database_guard
from quoin_devtools.testing import normalize_postgres_url, quote_identifier

from app.backup import create_backup

_TEST_DATABASE_URL_ENV = "GATEWAY_TEST_DATABASE_URL"
_TEST_ALLOW_DESTRUCTIVE_ENV = "GATEWAY_TEST_ALLOW_DESTRUCTIVE"


def _missing_prerequisites() -> list[str]:
    missing: list[str] = []
    if not os.environ.get(_TEST_DATABASE_URL_ENV, "").strip():
        missing.append(f"{_TEST_DATABASE_URL_ENV} is not set")
    if shutil.which("pg_dump") is None:
        missing.append("pg_dump is not on PATH")
    if shutil.which("pg_restore") is None:
        missing.append("pg_restore is not on PATH")
    return missing


def _require_prerequisites() -> None:
    missing = _missing_prerequisites()
    if missing:
        pytest.fail(
            "real-PG backup/restore round-trip prerequisites missing: "
            + "; ".join(missing)
            + " (the dedicated CI backup-restore job provisions PostgreSQL 19 "
            "and installs matching-major client tools)"
        )


def _guarded_pg_base_url() -> str:
    raw = os.environ.get(_TEST_DATABASE_URL_ENV, "").strip()
    assert raw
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


def test_real_postgres_dump_restore_round_trip(tmp_path: Path):
    _require_prerequisites()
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
        manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
        dump_path = result.manifest_path.parent / result.dump_file_name
        dump_bytes = dump_path.read_bytes()
        # Restore step 1: verify the set's manifest hash before restoring.
        assert hashlib.sha256(dump_bytes).hexdigest() == manifest["dump"]["sha256"]
        assert len(dump_bytes) == manifest["dump"]["size_bytes"]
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
