"""Git-backed skill sources and their sync revision history (EAB-54)

Expand-only: creates ``skill_sources`` (fetch coordinates, encrypted
credential, schedule/status) and ``skill_source_revisions`` (immutable
per-attempt commit/manifest/diff trail), and adds nullable source-ownership
columns to ``skill_catalog_entries`` so a synced entry can be distinguished
from a hand-authored one. No backfill: existing entries keep
``source_id = NULL`` (manually managed).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-19 00:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skill_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("is_global", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("repo_url", sa.String(length=2048), nullable=False),
        sa.Column("ref", sa.String(length=200), server_default=sa.text("'main'"), nullable=False),
        sa.Column(
            "source_mode",
            sa.String(length=16),
            server_default=sa.text("'track'"),
            nullable=False,
        ),
        sa.Column("subdir", sa.String(length=500), server_default=sa.text("''"), nullable=False),
        sa.Column("credential_ct", sa.Text(), nullable=True),
        sa.Column("credential_hint", sa.String(length=64), nullable=True),
        sa.Column("schedule_seconds", sa.Integer(), nullable=False),
        sa.Column("auto_apply", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("next_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_commit", sa.String(length=40), nullable=True),
        sa.Column("last_good_commit", sa.String(length=40), nullable=True),
        sa.Column(
            "last_status",
            sa.String(length=16),
            server_default=sa.text("'never'"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id", "is_global", "label", name="uq_skill_source_scope_label"
        ),
    )
    op.create_index(
        op.f("ix_skill_sources_workspace_id"), "skill_sources", ["workspace_id"], unique=False
    )
    op.create_index(
        op.f("ix_skill_sources_is_global"), "skill_sources", ["is_global"], unique=False
    )

    op.create_table(
        "skill_source_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("commit_sha", sa.String(length=40), nullable=True),
        sa.Column(
            "state",
            sa.String(length=16),
            server_default=sa.text("'staged'"),
            nullable=False,
        ),
        sa.Column(
            "manifest",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "diff",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["source_id"], ["skill_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_skill_source_revisions_source_id"),
        "skill_source_revisions",
        ["source_id"],
        unique=False,
    )

    op.add_column("skill_catalog_entries", sa.Column("source_id", sa.Integer(), nullable=True))
    op.add_column(
        "skill_catalog_entries", sa.Column("source_path", sa.String(length=500), nullable=True)
    )
    op.add_column(
        "skill_catalog_entries", sa.Column("source_commit", sa.String(length=40), nullable=True)
    )
    op.create_foreign_key(
        "fk_skill_catalog_entries_source_id",
        "skill_catalog_entries",
        "skill_sources",
        ["source_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Existing-table index: expand/contract discipline requires CONCURRENTLY,
    # which cannot run inside Alembic's transaction.
    with op.get_context().autocommit_block():
        op.create_index(
            op.f("ix_skill_catalog_entries_source_id"),
            "skill_catalog_entries",
            ["source_id"],
            unique=False,
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            op.f("ix_skill_catalog_entries_source_id"),
            table_name="skill_catalog_entries",
            postgresql_concurrently=True,
        )
    op.drop_constraint(
        "fk_skill_catalog_entries_source_id", "skill_catalog_entries", type_="foreignkey"
    )
    op.drop_column("skill_catalog_entries", "source_commit")
    op.drop_column("skill_catalog_entries", "source_path")
    op.drop_column("skill_catalog_entries", "source_id")
    op.drop_index(op.f("ix_skill_source_revisions_source_id"), table_name="skill_source_revisions")
    op.drop_table("skill_source_revisions")
    op.drop_index(op.f("ix_skill_sources_is_global"), table_name="skill_sources")
    op.drop_index(op.f("ix_skill_sources_workspace_id"), table_name="skill_sources")
    op.drop_table("skill_sources")
