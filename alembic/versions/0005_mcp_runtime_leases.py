"""Add DB-backed runtime leases for MCP ownership

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-20 10:00:00.000000

A lease lets exactly one gateway replica own a downstream MCP's container and
process-local session. Non-owners return a retryable 503 instead of fighting
over shared container/volume names.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_runtime_leases",
        sa.Column("mcp_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["mcp_id"], ["mcps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("mcp_id"),
    )
    op.create_index(
        op.f("ix_mcp_runtime_leases_owner_id"),
        "mcp_runtime_leases",
        ["owner_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_mcp_runtime_leases_owner_id"), table_name="mcp_runtime_leases")
    op.drop_table("mcp_runtime_leases")
