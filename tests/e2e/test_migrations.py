"""Guards that keep the Alembic baseline in sync with the ORM models.

The reset fixture builds the schema with ``create_all`` for speed, so
these tests exist to prove the migration path itself is correct:
* upgrading an empty database produces exactly the ORM schema (drift guard),
* the app's startup ``init_db`` migrates + seeds from empty,
* upgrading seeded data from an old revision to head preserves rows/values
  (``_seed_minimal_graph`` / ``_run_upgrade_preserves_data`` are the reusable
  harness for future revisions such as a ``0002``),
* every label of the native enum types exists in the migrated schema and is
  insertable/readable via the ORM after empty->head.

The single-head guard is service-free and lives in
``tests/static/test_migration_heads.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from enum import Enum as PyEnum
from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Enum as SAEnum
from sqlalchemy import select, text

from mcp_gateway.db import models  # noqa: F401
from mcp_gateway.db import session as db_session
from mcp_gateway.db.base import Base
from mcp_gateway.db.enums import (
    ApprovalStatus,
    AuthType,
    MCPEventPhase,
    MCPEventStatus,
)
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


def _enum_value(value: Any) -> str:
    return value.value if isinstance(value, PyEnum) else str(value)


def _native_enum_labels(enum_name: str) -> list[str]:
    """Labels the ORM declares for a native enum type, derived from metadata."""
    for table in Base.metadata.tables.values():
        for column in table.columns:
            col_type = column.type
            if isinstance(col_type, SAEnum) and col_type.native_enum and col_type.name == enum_name:
                return list(col_type.enums)
    raise AssertionError(f"native enum {enum_name!r} is not declared by the ORM")


async def _seed_minimal_graph() -> dict[str, Any]:
    """Seed one representative row per table across the main FK chains.

    Uses the current ORM models except where a later migration added columns
    to a seeded table: ``skill_catalog_entries`` is inserted through SQLAlchemy
    Core over its pre-0008 columns only (0008 adds ``source_*``), so
    ``from_rev`` only needs to cover the columns actually referenced here. A
    future revision that adds a column to another seeded table must adapt this
    seed the same way or pin ``from_rev`` accordingly.
    """
    assert db_session.session_factory is not None
    expires_at = datetime(2030, 1, 1, tzinfo=UTC)
    async with db_session.session_factory() as db:
        workspace = models.Workspace(
            name="Preserve WS", slug="preserve-ws", description="migration preservation seed"
        )
        user = models.User(
            username="preserve-user",
            oidc_subject="preserve-subject",
            display_name="Preserve User",
            email="preserve@example.com",
        )
        group = models.Group(name="Preserve Group", slug="preserve-group")
        db.add_all([workspace, user, group])
        await db.flush()
        db.add_all(
            [
                models.GroupMember(group_id=group.id, user_id=user.id, role="owner"),
                models.WorkspaceMember(
                    workspace_id=workspace.id,
                    user_id=user.id,
                    role="admin",
                    source_group_id=group.id,
                ),
                models.WorkspaceGroup(workspace_id=workspace.id, group_id=group.id, role="member"),
            ]
        )
        mcp = models.Mcp(
            workspace_id=workspace.id,
            name="preserve-mcp",
            catalog_key="preserve-catalog",
            container_json={"image": "preserve:latest"},
            env={},
        )
        policy = models.Policy(
            workspace_id=workspace.id,
            name="preserve-policy",
            allowed_ips=[{"cidr": "127.0.0.1/32"}],
        )
        db.add_all([mcp, policy])
        await db.flush()
        # 0008 adds source_id/source_path/source_commit to this table; an ORM
        # entity insert/select would reference them while seeded at 0007.
        entry_table = models.SkillCatalogEntry.__table__
        skill_entry_id = (
            await db.execute(
                entry_table.insert()
                .values(
                    workspace_id=workspace.id,
                    name="preserve-skill",
                    description="preservation skill",
                    manifest="manifest",
                    catalog_token="preserve-token",
                    version="v1",
                    revision=3,
                )
                .returning(entry_table.c.id)
            )
        ).scalar_one()
        agent = models.Agent(
            workspace_id=workspace.id,
            name="preserve-agent",
            auth_type=AuthType.API_KEY,
            owner_user_id=user.id,
            api_key_hash="d" * 64,
            key_prefix="mcpk_preserve",
        )
        db.add(agent)
        await db.flush()
        await db.execute(
            models.agent_policies.insert().values(agent_id=agent.id, policy_id=policy.id)
        )
        db.add_all(
            [
                models.SkillCatalogFile(
                    entry_id=skill_entry_id,
                    path="SKILL.md",
                    content="body",
                    digest="b" * 71,
                    size=4,
                ),
                models.PolicyPermission(
                    policy_id=policy.id, mcp_id=mcp.id, tool_name="echo", requires_hitl=True
                ),
                models.McpConnectionEvent(
                    mcp_id=mcp.id,
                    operation="connect",
                    status=MCPEventStatus.OK,
                    phase=MCPEventPhase.CONNECTED,
                    code="ok",
                    message="connected",
                    tool_count=1,
                ),
                models.ToolApproval(
                    agent_id=agent.id,
                    policy_id=policy.id,
                    mcp_id=mcp.id,
                    tool_name="echo",
                    arguments={"v": 1},
                    args_hash="c" * 64,
                    status=ApprovalStatus.APPROVED,
                    webhook_url="https://example.invalid/hook",
                    expires_at=expires_at,
                ),
                models.ConfigState(id=1, revision=7),
                models.AppConfig(
                    key="preserve_key",
                    value={"enabled": True, "level": 3},
                    revision=5,
                    updated_by="migration-test",
                ),
                models.AppSecret(
                    key="preserve_secret",
                    ciphertext="encrypted-preserve",
                    hint="abcd...wxyz",
                    revision=2,
                    updated_by="migration-test",
                ),
            ]
        )
        await db.commit()
        return {
            "workspace_id": workspace.id,
            "workspace_slug": workspace.slug,
            "user_id": user.id,
            "group_id": group.id,
            "agent_id": agent.id,
            "agent_guid": agent.guid,
            "mcp_id": mcp.id,
            "policy_id": policy.id,
            "skill_entry_id": skill_entry_id,
            "skill_token": "preserve-token",
        }


async def _read_graph_snapshot() -> dict[str, Any]:
    """Plain-data snapshot of the seeded graph (timestamps excluded)."""
    assert db_session.session_factory is not None
    async with db_session.session_factory() as db:

        async def all_rows(model: Any) -> list[Any]:
            # Composite-PK tables (memberships, shares) have no ``id`` column.
            order = list(model.__table__.primary_key.columns)
            result = await db.execute(select(model).order_by(*order))
            return list(result.scalars().all())

        workspaces = await all_rows(models.Workspace)
        users = await all_rows(models.User)
        groups = await all_rows(models.Group)
        group_members = await all_rows(models.GroupMember)
        workspace_members = await all_rows(models.WorkspaceMember)
        workspace_groups = await all_rows(models.WorkspaceGroup)
        agents = await all_rows(models.Agent)
        policies = await all_rows(models.Policy)
        permissions = await all_rows(models.PolicyPermission)
        mcps = await all_rows(models.Mcp)
        events = await all_rows(models.McpConnectionEvent)
        approvals = await all_rows(models.ToolApproval)
        # Project only pre-0008 columns: selecting the ORM entity at 0007
        # would reference source_id/source_path/source_commit.
        entry_table = models.SkillCatalogEntry.__table__
        skill_entries = (
            await db.execute(
                select(
                    entry_table.c.id,
                    entry_table.c.name,
                    entry_table.c.catalog_token,
                    entry_table.c.version,
                    entry_table.c.revision,
                ).order_by(entry_table.c.id)
            )
        ).all()
        skill_files = await all_rows(models.SkillCatalogFile)
        config_states = await all_rows(models.ConfigState)
        agent_policies_result = await db.execute(
            select(models.agent_policies.c.agent_id, models.agent_policies.c.policy_id).order_by(
                models.agent_policies.c.agent_id, models.agent_policies.c.policy_id
            )
        )
        app_configs = list(
            (await db.execute(select(models.AppConfig).order_by(models.AppConfig.key)))
            .scalars()
            .all()
        )
        app_secrets = list(
            (await db.execute(select(models.AppSecret).order_by(models.AppSecret.key)))
            .scalars()
            .all()
        )
        return {
            "workspaces": [{"id": r.id, "name": r.name, "slug": r.slug} for r in workspaces],
            "users": [
                {
                    "id": r.id,
                    "username": r.username,
                    "oidc_subject": r.oidc_subject,
                    "enabled": r.enabled,
                }
                for r in users
            ],
            "groups": [{"id": r.id, "name": r.name, "slug": r.slug} for r in groups],
            "group_members": [
                {"group_id": r.group_id, "user_id": r.user_id, "role": r.role}
                for r in group_members
            ],
            "workspace_members": [
                {
                    "workspace_id": r.workspace_id,
                    "user_id": r.user_id,
                    "role": r.role,
                    "source_group_id": r.source_group_id,
                }
                for r in workspace_members
            ],
            "workspace_groups": [
                {"workspace_id": r.workspace_id, "group_id": r.group_id, "role": r.role}
                for r in workspace_groups
            ],
            "agents": [
                {
                    "id": r.id,
                    "name": r.name,
                    "guid": r.guid,
                    "auth_type": _enum_value(r.auth_type),
                    "owner_user_id": r.owner_user_id,
                    "api_key_hash": r.api_key_hash,
                    "key_prefix": r.key_prefix,
                }
                for r in agents
            ],
            "agent_policies": [
                {"agent_id": agent_id, "policy_id": policy_id}
                for agent_id, policy_id in agent_policies_result.all()
            ],
            "policies": [
                {
                    "id": r.id,
                    "name": r.name,
                    "allowed_ips": r.allowed_ips,
                }
                for r in policies
            ],
            "policy_permissions": [
                {
                    "id": r.id,
                    "policy_id": r.policy_id,
                    "mcp_id": r.mcp_id,
                    "tool_name": r.tool_name,
                    "requires_hitl": r.requires_hitl,
                }
                for r in permissions
            ],
            "mcps": [
                {
                    "id": r.id,
                    "name": r.name,
                    "catalog_key": r.catalog_key,
                    "container_json": r.container_json,
                }
                for r in mcps
            ],
            "mcp_connection_events": [
                {
                    "id": r.id,
                    "mcp_id": r.mcp_id,
                    "operation": r.operation,
                    "status": _enum_value(r.status),
                    "phase": _enum_value(r.phase),
                    "code": r.code,
                    "message": r.message,
                    "tool_count": r.tool_count,
                }
                for r in events
            ],
            "tool_approvals": [
                {
                    "id": r.id,
                    "agent_id": r.agent_id,
                    "policy_id": r.policy_id,
                    "mcp_id": r.mcp_id,
                    "tool_name": r.tool_name,
                    "arguments": r.arguments,
                    "args_hash": r.args_hash,
                    "status": _enum_value(r.status),
                }
                for r in approvals
            ],
            "skill_catalog_entries": [
                {
                    "id": r.id,
                    "name": r.name,
                    "catalog_token": r.catalog_token,
                    "version": r.version,
                    "revision": r.revision,
                }
                for r in skill_entries
            ],
            "skill_catalog_files": [
                {
                    "id": r.id,
                    "entry_id": r.entry_id,
                    "path": r.path,
                    "content": r.content,
                    "digest": r.digest,
                    "size": r.size,
                }
                for r in skill_files
            ],
            "config_state": [{"id": r.id, "revision": r.revision} for r in config_states],
            "app_config": [
                {
                    "key": r.key,
                    "value": r.value,
                    "revision": r.revision,
                    "updated_by": r.updated_by,
                }
                for r in app_configs
            ],
            "app_secrets": [
                {
                    "key": r.key,
                    "ciphertext": r.ciphertext,
                    "hint": r.hint,
                    "revision": r.revision,
                }
                for r in app_secrets
            ],
        }


async def _run_upgrade_preserves_data(
    from_rev: str,
) -> tuple[dict[str, Any], dict, dict, tuple[Any, ...]]:
    """Drop schema -> upgrade to ``from_rev`` -> seed -> snapshot -> upgrade
    head -> snapshot -> 0008 source columns. Reusable template: point
    ``from_rev`` at the revision before a new migration (e.g. ``0001`` before
    a future ``0002``).
    """
    await _drop_schema()
    async with _eng().connect() as conn:
        await conn.run_sync(_upgrade, from_rev)
    expected = await _seed_minimal_graph()
    before = await _read_graph_snapshot()
    async with _eng().connect() as conn:
        await conn.run_sync(_upgrade)
    after = await _read_graph_snapshot()
    async with _eng().connect() as conn:
        entry_source = tuple(
            (
                await conn.execute(
                    text("SELECT source_id, source_path, source_commit FROM skill_catalog_entries")
                )
            ).one()
        )
    return expected, before, after, entry_source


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


def test_upgrade_preserves_data_0007_to_head(fresh_db) -> None:
    """Seeded rows survive upgrading from 0007 to head (0008, EAB-54).

    The seed uses current ORM models, so ``from_rev`` must be a revision
    whose schema covers every seeded column. 0008 adds nullable
    ``source_id``/``source_path``/``source_commit`` to ``skill_catalog_entries``,
    which the ORM insert includes, so the pin moved from 0005 to 0007
    (0006/0007 only changed catalog revision tables the seed does not
    write). Seeding at 0007 and upgrading to head exercises 0008
    preservation for real; 0008 downgrade has its own round-trip test
    below.
    """
    expected, before, after, entry_source = asyncio.run(_run_upgrade_preserves_data("0007"))
    assert before == after
    # 0008 adds nullable source columns without backfilling existing entries.
    assert entry_source == (None, None, None)
    # One seeded row in every snapshotted table.
    assert {name: len(rows) for name, rows in after.items()} == {name: 1 for name in after}
    assert after["workspaces"][0]["slug"] == expected["workspace_slug"] == "preserve-ws"
    assert after["workspace_members"][0]["source_group_id"] == expected["group_id"]
    assert after["agents"][0]["guid"] == expected["agent_guid"]
    assert after["agents"][0]["auth_type"] == "api_key"
    assert after["agent_policies"] == [
        {"agent_id": expected["agent_id"], "policy_id": expected["policy_id"]}
    ]
    assert after["mcps"][0]["catalog_key"] == "preserve-catalog"
    assert after["mcps"][0]["container_json"] == {"image": "preserve:latest"}
    assert after["policy_permissions"][0]["tool_name"] == "echo"
    assert after["mcp_connection_events"][0]["status"] == "ok"
    assert after["mcp_connection_events"][0]["phase"] == "connected"
    assert after["tool_approvals"][0]["status"] == "approved"
    assert after["skill_catalog_entries"][0]["catalog_token"] == expected["skill_token"]
    assert after["skill_catalog_entries"][0]["revision"] == 3
    assert after["skill_catalog_files"][0]["path"] == "SKILL.md"
    assert after["config_state"] == [{"id": 1, "revision": 7}]
    assert after["app_config"][0]["value"] == {"enabled": True, "level": 3}
    assert after["app_config"][0]["revision"] == 5
    assert after["app_secrets"][0]["ciphertext"] == "encrypted-preserve"


def test_catalog_revisions_migration_round_trip(fresh_db) -> None:
    """0006 downgrade drops revisions + pointer; re-upgrade restores shape."""

    async def run() -> None:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO mcp_catalog_revisions "
                    "(content_hash, snapshot, source, state, preflight_errors, diff, hitl_impact) "
                    "VALUES ('" + "a" * 64 + "', '[]', 'startup-sync', "
                    "'promoted', '[]', '{}', '[]')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO catalog_state "
                    "(id, revision, promoted_revision_id) VALUES (1, 1, 1)"
                )
            )
        async with _eng().connect() as conn:
            await conn.run_sync(_downgrade, "0005")
        async with _eng().connect() as conn:
            tables = (
                await conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                        "AND tablename='mcp_catalog_revisions'"
                    )
                )
            ).all()
            assert tables == []
            columns = (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name='catalog_state' AND column_name LIKE '%promoted%'"
                    )
                )
            ).all()
            assert columns == []
        # Re-upgrade restores the 0006 shape and the singleton row survives.
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().connect() as conn:
            diffs = await conn.run_sync(_diffs)
            assert diffs == [], diffs
            revision = (
                await conn.execute(text("SELECT revision FROM catalog_state WHERE id=1"))
            ).scalar_one()
            assert revision == 1

    asyncio.run(run())


def _downgrade(sync_conn, target: str = "0001") -> None:
    from alembic import command

    cfg = alembic_config()
    cfg.attributes["connection"] = sync_conn
    command.downgrade(cfg, target)


def test_recheck_migration_round_trip(fresh_db) -> None:
    """0007 downgrade drops only the re-check columns (row survives).

    Re-upgrading re-adds them with defaults; the already-promoted row is
    backfilled unavailable (no pre-0007 capture exists), exercising the
    migration backfill.
    """

    async def run() -> None:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO mcp_catalog_revisions "
                    "(content_hash, snapshot, source, state, preflight_errors, diff, "
                    "hitl_impact, promoted_at, hitl_recheck_status, hitl_recheck_at, "
                    "hitl_recheck_report) VALUES ('" + "b" * 64 + "', '[]', 'startup-sync', "
                    "'promoted', '[]', '{}', '[]', now(), 'complete', now(), "
                    '\'{"version": 1, "status": "complete"}\')'
                )
            )
        async with _eng().connect() as conn:
            await conn.run_sync(_downgrade, "0006")
        async with _eng().connect() as conn:
            tables = (
                await conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                        "AND tablename='mcp_catalog_revisions'"
                    )
                )
            ).all()
            assert len(tables) == 1
            columns = (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name='mcp_catalog_revisions' "
                        "AND column_name LIKE 'hitl_recheck%'"
                    )
                )
            ).all()
            assert columns == []
            surviving = (
                await conn.execute(text("SELECT count(*) FROM mcp_catalog_revisions"))
            ).scalar_one()
            assert surviving == 1
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().connect() as conn:
            diffs = await conn.run_sync(_diffs)
            assert diffs == [], diffs
            status = (
                await conn.execute(text("SELECT hitl_recheck_status FROM mcp_catalog_revisions"))
            ).scalar_one()
            # Backfill: promoted-before-0007 rows are unavailable, not pending.
            assert status == "unavailable"

    asyncio.run(run())


def test_skill_sources_migration_round_trip(fresh_db) -> None:
    """0008 downgrade drops source tables/columns; re-upgrade restores shape.

    Existing entries survive (the source columns are nullable and not
    backfilled), so a hand-authored entry stays manually managed.
    """

    async def run() -> None:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO workspaces (name, slug) "
                    "VALUES ('Source upgrade', 'source-upgrade')"
                )
            )
            workspace_id = (
                await conn.execute(text("SELECT id FROM workspaces WHERE slug = 'source-upgrade'"))
            ).scalar_one()
            await conn.execute(
                text(
                    "INSERT INTO skill_catalog_entries "
                    "(workspace_id, is_global, name, description, manifest, "
                    "catalog_token, version, revision) "
                    "VALUES (:workspace_id, false, 'source-skill', 'source skill', "
                    "'manifest', 'source-token', 'v1', 1)"
                ),
                {"workspace_id": workspace_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO skill_sources "
                    "(workspace_id, label, repo_url, schedule_seconds) "
                    "VALUES (:workspace_id, 'source', "
                    "'https://example.invalid/repo.git', 3600)"
                ),
                {"workspace_id": workspace_id},
            )
            source_id = (
                await conn.execute(
                    text("SELECT id FROM skill_sources WHERE workspace_id = :workspace_id"),
                    {"workspace_id": workspace_id},
                )
            ).scalar_one()
            await conn.execute(
                text(
                    "UPDATE skill_catalog_entries SET source_id = :source_id, "
                    "source_path = 'skills/source', source_commit = :commit "
                    "WHERE workspace_id = :workspace_id"
                ),
                {"source_id": source_id, "commit": "a" * 40, "workspace_id": workspace_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO skill_source_revisions "
                    "(source_id, commit_sha, state, manifest, diff) "
                    "VALUES (:source_id, :commit, 'staged', '[]', '{}')"
                ),
                {"source_id": source_id, "commit": "b" * 40},
            )
        async with _eng().connect() as conn:
            await conn.run_sync(_downgrade, "0007")
        async with _eng().connect() as conn:
            tables = (
                await conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                        "AND tablename IN ('skill_sources', 'skill_source_revisions')"
                    )
                )
            ).all()
            assert tables == []
            columns = (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name='skill_catalog_entries' "
                        "AND column_name LIKE 'source_%'"
                    )
                )
            ).all()
            assert columns == []
            surviving = (
                await conn.execute(text("SELECT count(*) FROM skill_catalog_entries"))
            ).scalar_one()
            assert surviving == 1
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        async with _eng().connect() as conn:
            diffs = await conn.run_sync(_diffs)
            assert diffs == [], diffs
            entry_source = (
                await conn.execute(text("SELECT source_id FROM skill_catalog_entries"))
            ).scalar_one()
            # No backfill: a pre-0008 entry stays manually managed.
            assert entry_source is None
            sources = (await conn.execute(text("SELECT count(*) FROM skill_sources"))).scalar_one()
            assert sources == 0

    asyncio.run(run())


def test_rate_limit_counters_migration_round_trip(fresh_db) -> None:
    """0002 creates rate_limit_counters, round-trips a row, and downgrades cleanly.

    The preservation fixture above stays untouched on purpose: its snapshot
    enumerates seeded tables explicitly, so the new (empty at upgrade time)
    counter table needs no fixture change — this test covers 0002 directly.
    """

    async def run() -> tuple[int, int, int]:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        assert db_session.session_factory is not None
        async with db_session.session_factory() as db:
            db.add(
                models.RateLimitCounter(
                    scope="agent_tool_calls",
                    key="42",
                    window_start=1765500000,
                    count=3,
                    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
                )
            )
            await db.commit()
        async with db_session.session_factory() as db:
            row = await db.get(models.RateLimitCounter, ("agent_tool_calls", "42", 1765500000))
            assert row is not None
            inserted_count = row.count
        async with _eng().connect() as conn:
            await conn.run_sync(_downgrade, "0001")
            tables_at_0001 = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_tables WHERE schemaname='public' "
                        "AND tablename = 'rate_limit_counters'"
                    )
                )
            ).scalar_one()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
            tables_at_head = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_tables WHERE schemaname='public' "
                        "AND tablename = 'rate_limit_counters'"
                    )
                )
            ).scalar_one()
            rows_at_head = (
                await conn.execute(text("SELECT count(*) FROM rate_limit_counters"))
            ).scalar_one()
        return int(inserted_count), int(tables_at_0001), int(tables_at_head) + int(rows_at_head)

    assert asyncio.run(run()) == (3, 0, 1)


def test_all_enum_labels_usable_after_empty_to_head(fresh_db) -> None:
    """Every native-enum label exists post-migration and round-trips via ORM.

    Expected labels come from the ORM metadata (mirrored against the Python
    enums in ``db/enums.py``), so a migration that forgets
    ``ALTER TYPE ... ADD VALUE`` for a new label fails here.
    """
    assert {e.value for e in AuthType} == set(_native_enum_labels("authtype"))
    assert {e.value for e in MCPEventStatus} == set(_native_enum_labels("mcpeventstatus"))
    assert {e.value for e in MCPEventPhase} == set(_native_enum_labels("mcpeventphase"))
    assert {e.value for e in ApprovalStatus} == set(_native_enum_labels("approvalstatus"))

    async def run() -> dict[str, set[str]]:
        await _drop_schema()
        async with _eng().connect() as conn:
            await conn.run_sync(_upgrade)
        # The migrated Postgres types carry exactly the ORM labels.
        async with _eng().connect() as conn:
            for enum_name in (
                "authtype",
                "mcpeventstatus",
                "mcpeventphase",
                "approvalstatus",
            ):
                db_labels = set(
                    (
                        await conn.execute(
                            text(
                                """
                                SELECT e.enumlabel FROM pg_type t
                                JOIN pg_enum e ON t.oid = e.enumtypid
                                WHERE t.typname = :name
                                """
                            ),
                            {"name": enum_name},
                        )
                    )
                    .scalars()
                    .all()
                )
                assert db_labels == set(_native_enum_labels(enum_name)), enum_name
        assert db_session.session_factory is not None
        expires_at = datetime(2030, 1, 1, tzinfo=UTC)
        pairs: list[tuple[str, str]] = []
        status_labels = _native_enum_labels("mcpeventstatus")
        phase_labels = _native_enum_labels("mcpeventphase")
        for idx, phase in enumerate(phase_labels):
            pairs.append((status_labels[idx % len(status_labels)], phase))
        for status in status_labels:
            if status not in {s for s, _ in pairs}:
                pairs.append((status, phase_labels[0]))
        async with db_session.session_factory() as db:
            workspace = models.Workspace(name="Enum WS", slug="enum-ws")
            db.add(workspace)
            await db.flush()
            mcp = models.Mcp(
                workspace_id=workspace.id,
                name="enum-mcp",
                catalog_key="enum-catalog",
                container_json={},
                env={},
            )
            policy = models.Policy(workspace_id=workspace.id, name="enum-policy")
            db.add_all([mcp, policy])
            await db.flush()
            agents = []
            for idx, label in enumerate(_native_enum_labels("authtype")):
                agent = models.Agent(
                    workspace_id=workspace.id,
                    name=f"enum-agent-{label}",
                    auth_type=label,
                    api_key_hash=f"{idx:064x}",
                    key_prefix=label[:16],
                )
                agents.append(agent)
                db.add(agent)
            await db.flush()
            for status, phase in pairs:
                db.add(
                    models.McpConnectionEvent(
                        mcp_id=mcp.id,
                        operation="connect",
                        status=status,
                        phase=phase,
                        code="ok",
                        message=f"{status}/{phase}",
                    )
                )
            for idx, label in enumerate(_native_enum_labels("approvalstatus")):
                db.add(
                    models.ToolApproval(
                        agent_id=agents[0].id,
                        policy_id=policy.id,
                        mcp_id=mcp.id,
                        tool_name="echo",
                        arguments={},
                        args_hash=f"{idx:064x}",
                        status=label,
                        webhook_url="https://example.invalid/hook",
                        expires_at=expires_at,
                    )
                )
            await db.commit()
            workspace_id = workspace.id
            mcp_id = mcp.id
        # Read back through a fresh session so values come from Postgres.
        async with db_session.session_factory() as db:
            agents = list(
                (
                    await db.execute(
                        select(models.Agent).where(models.Agent.workspace_id == workspace_id)
                    )
                )
                .scalars()
                .all()
            )
            events = list(
                (
                    await db.execute(
                        select(models.McpConnectionEvent).where(
                            models.McpConnectionEvent.mcp_id == mcp_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            approvals = list(
                (
                    await db.execute(
                        select(models.ToolApproval).where(models.ToolApproval.mcp_id == mcp_id)
                    )
                )
                .scalars()
                .all()
            )
        return {
            "authtype": {_enum_value(a.auth_type) for a in agents},
            "mcpeventstatus": {_enum_value(e.status) for e in events},
            "mcpeventphase": {_enum_value(e.phase) for e in events},
            "approvalstatus": {_enum_value(a.status) for a in approvals},
        }

    got = asyncio.run(run())
    for enum_name, labels in got.items():
        assert labels == set(_native_enum_labels(enum_name)), enum_name
