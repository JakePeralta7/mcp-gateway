"""Add per-catalog network isolation flag

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-21 23:00:00.000000

Allows a stdio MCP catalog entry to run with ``--network=none``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "mcp_catalog_entries",
        sa.Column(
            "disable_network",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("mcp_catalog_entries", "disable_network")
