"""Move the MCP catalog into Postgres

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-19 14:00:00.000000

The shipped YAML presets are still used to seed a fresh installation, but the
database is authoritative from first boot onward. Admins create, edit and delete
entries through the UI; a global revision gives optimistic concurrency and
cross-replica reload notifications.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_catalog_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("image", sa.String(length=500), nullable=False),
        sa.Column("command", JSONB(), nullable=False),
        sa.Column("env", JSONB(), nullable=False),
        sa.Column(
            "persistent",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("data_path", sa.String(length=500), nullable=True),
        sa.Column("tool_annotations", JSONB(), nullable=False),
        sa.Column("transport", sa.String(length=16), nullable=False),
        sa.Column("container_port", sa.Integer(), nullable=True),
        sa.Column("path", sa.String(length=200), nullable=False),
        sa.Column(
            "publish",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("network", sa.String(length=255), nullable=True),
        sa.Column("headers", JSONB(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("seed_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "deleted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_mcp_catalog_entries_key"), "mcp_catalog_entries", ["key"], unique=True
    )
    op.create_index(
        op.f("ix_mcp_catalog_entries_deleted"), "mcp_catalog_entries", ["deleted"], unique=False
    )
    op.create_table(
        "catalog_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    conn = op.get_bind()
    conn.execute(
        sa.text("INSERT INTO catalog_state (id, revision) VALUES (1, 1) ON CONFLICT DO NOTHING")
    )


def downgrade() -> None:
    op.drop_table("catalog_state")
    op.drop_index(op.f("ix_mcp_catalog_entries_deleted"), table_name="mcp_catalog_entries")
    op.drop_index(op.f("ix_mcp_catalog_entries_key"), table_name="mcp_catalog_entries")
    op.drop_table("mcp_catalog_entries")
