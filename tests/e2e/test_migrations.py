"""Guards that keep the Alembic baseline in sync with the ORM models.

The autouse reset fixture builds the schema with ``create_all`` for speed, so
these tests exist to prove the migration path itself is correct:
* upgrading an empty database produces exactly the ORM schema (drift guard),
* the app's startup ``init_db`` migrates + seeds from empty.

The single-head guard is service-free and lives in
``tests/static/test_migration_heads.py``.
"""

from __future__ import annotations

import asyncio

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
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


def test_upgrade_from_empty_matches_models(fresh_db) -> None:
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


def test_init_db_migrates_and_seeds_from_empty(fresh_db) -> None:
    async def run() -> int:
        await _drop_schema()
        await db_session.init_db()
        async with _eng().connect() as conn:
            return (await conn.execute(text("SELECT count(*) FROM workspaces"))).scalar_one()

    assert asyncio.run(run()) == 1


def test_skill_catalog_entries_cascade_on_workspace_delete(fresh_db) -> None:
    async def run() -> tuple[int, int]:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO workspaces (name, slug) "
                    "VALUES ('Cascade upgrade', 'cascade-upgrade')"
                )
            )
            workspace_id = (
                await conn.execute(text("SELECT id FROM workspaces WHERE slug = 'cascade-upgrade'"))
            ).scalar_one()
            await conn.execute(
                text("""
                    INSERT INTO skill_catalog_entries
                        (workspace_id, is_global, name, description, manifest,
                         catalog_token, version, revision)
                    VALUES
                        (:workspace_id, false, 'local', 'local', 'manifest',
                         'local-token', 'v1', 1),
                        (:workspace_id, true, 'global', 'global', 'manifest',
                         'global-token', 'v1', 1)
                """),
                {"workspace_id": workspace_id},
            )
            entry_id = (
                await conn.execute(
                    text(
                        "SELECT id FROM skill_catalog_entries "
                        "WHERE workspace_id = :workspace_id AND is_global = false"
                    ),
                    {"workspace_id": workspace_id},
                )
            ).scalar_one()
            await conn.execute(
                text(
                    "INSERT INTO skill_catalog_files (entry_id, path, content, digest, size) "
                    "VALUES (:entry_id, 'SKILL.md', 'body', :digest, 4)"
                ),
                {"entry_id": entry_id, "digest": "a" * 71},
            )
            files_before = (
                await conn.execute(text("SELECT count(*) FROM skill_catalog_files"))
            ).scalar_one()
            assert files_before == 1
        async with _eng().begin() as conn:
            await conn.execute(text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id})
        async with _eng().connect() as conn:
            entries = (
                await conn.execute(
                    text("SELECT count(*) FROM skill_catalog_entries WHERE workspace_id = :id"),
                    {"id": workspace_id},
                )
            ).scalar_one()
            files = (
                await conn.execute(text("SELECT count(*) FROM skill_catalog_files"))
            ).scalar_one()
        return int(entries), int(files)

    assert asyncio.run(run()) == (0, 0)
