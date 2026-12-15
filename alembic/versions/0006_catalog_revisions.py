"""Staged catalog revisions + promoted pointer (T25a)

Expand-only: creates ``mcp_catalog_revisions`` (immutable catalog snapshots
with content hash, source, lifecycle state and the preflight/diff/HITL
result) and adds the nullable promoted/previous pointer columns to the
``catalog_state`` singleton (id=1, the same row every catalog write locks).

No backfill: existing deployments have no revision rows and a null pointer
after this migration. On the first startup sync after upgrade the resolved
catalog is captured as a *staged* revision (live rows untouched) and an
operator promotes it explicitly; fresh installs auto-promote (seed-once
behavior preserved). See docs/content/mcp-catalog/index.md.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15 00:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_catalog_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "source",
            sa.String(length=32),
            server_default=sa.text("'startup-sync'"),
            nullable=False,
        ),
        sa.Column(
            "state", sa.String(length=16), server_default=sa.text("'staged'"), nullable=False
        ),
        sa.Column("preflight_errors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("diff", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("hitl_impact", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_mcp_catalog_revisions_content_hash"),
        "mcp_catalog_revisions",
        ["content_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_mcp_catalog_revisions_state"), "mcp_catalog_revisions", ["state"], unique=False
    )
    op.add_column(
        "catalog_state",
        sa.Column("promoted_revision_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "catalog_state",
        sa.Column("previous_promoted_revision_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_catalog_state_promoted_revision_id",
        "catalog_state",
        "mcp_catalog_revisions",
        ["promoted_revision_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_catalog_state_previous_promoted_revision_id",
        "catalog_state",
        "mcp_catalog_revisions",
        ["previous_promoted_revision_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_catalog_state_previous_promoted_revision_id", "catalog_state")
    op.drop_constraint("fk_catalog_state_promoted_revision_id", "catalog_state")
    op.drop_column("catalog_state", "previous_promoted_revision_id")
    op.drop_column("catalog_state", "promoted_revision_id")
    op.drop_index(op.f("ix_mcp_catalog_revisions_state"), table_name="mcp_catalog_revisions")
    op.drop_index(op.f("ix_mcp_catalog_revisions_content_hash"), table_name="mcp_catalog_revisions")
    op.drop_table("mcp_catalog_revisions")
