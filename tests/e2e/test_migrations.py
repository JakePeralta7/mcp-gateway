"""Guards that keep the Alembic baseline in sync with the ORM models.

The autouse reset fixture builds the schema with ``create_all`` for speed, so
these tests exist to prove the migration path itself is correct:
* upgrading an empty database produces exactly the ORM schema (drift guard),
* the app's startup ``init_db`` migrates + seeds from empty,
* the history has a single linear head.
"""

from __future__ import annotations

import asyncio

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text

from mcp_gateway.db import models  # noqa: F401
from mcp_gateway.db import session as db_session
from mcp_gateway.db.base import Base
from mcp_gateway.db.migrate import alembic_config


def _eng():
    assert db_session.engine is not None
    return db_session.engine


def _upgrade(sync_conn, target: str = "head") -> None:
    from alembic import command

    cfg = alembic_config()
    cfg.attributes["connection"] = sync_conn
    command.upgrade(cfg, target)


def _diffs(sync_conn) -> list:
    ctx = MigrationContext.configure(sync_conn)
    return [
        d
        for d in compare_metadata(ctx, Base.metadata)
        # alembic's own bookkeeping table is not part of the ORM schema
        if not (d[0] == "remove_table" and d[1].name == "alembic_version")
    ]


async def _drop_schema() -> None:
    async with _eng().begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))


def test_upgrade_from_empty_matches_models() -> None:
    async def run() -> tuple[int, list]:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().connect() as conn:
            count = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_tables WHERE schemaname='public' "
                        "AND tablename <> 'alembic_version'"
                    )
                )
            ).scalar_one()
            diffs = await conn.run_sync(_diffs)
        return count, diffs

    count, diffs = asyncio.run(run())
    assert count == len(Base.metadata.tables)
    assert diffs == [], diffs


def test_init_db_migrates_and_seeds_from_empty() -> None:
    async def run() -> int:
        await _drop_schema()
        await db_session.init_db()
        async with _eng().connect() as conn:
            return (await conn.execute(text("SELECT count(*) FROM workspaces"))).scalar_one()

    assert asyncio.run(run()) == 1


def test_upgrade_from_0002_preserves_data() -> None:
    async def run() -> tuple[str, int, int]:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade, "0002")
        async with _eng().begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO workspaces (name, slug) VALUES ('Upgrade test', 'upgrade-test')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO app_settings (key, value) VALUES ('rbac_cache_ttl', '120')"
                )
            )
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().connect() as conn:
            workspace = (
                await conn.execute(text("SELECT slug FROM workspaces WHERE name = 'Upgrade test'"))
            ).scalar_one()
            ttl = (
                await conn.execute(
                    text("SELECT value FROM app_config WHERE key = 'rbac_cache_ttl'")
                )
            ).scalar_one()
            revision = (
                await conn.execute(text("SELECT revision FROM config_state WHERE id = 1"))
            ).scalar_one()
        return workspace, ttl, revision

    assert asyncio.run(run()) == ("upgrade-test", 120, 1)


def test_migration_history_has_single_head() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert len(script.get_heads()) == 1
