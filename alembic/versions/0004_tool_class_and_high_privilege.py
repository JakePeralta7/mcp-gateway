"""Tool-class grants (D5) and catalog high_privilege flag

Expand-only: adds nullable policy_permissions.tool_class (NULL keeps
legacy semantics) with a CHECK constraint, and mcp_catalog_entries.
high_privilege (default false) marking the MCPs that must not receive
a whole-MCP wildcard grant at policy write time.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-15 00:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "policy_permissions", sa.Column("tool_class", sa.String(length=20), nullable=True)
    )
    op.create_check_constraint(
        "ck_policy_permissions_tool_class",
        "policy_permissions",
        "tool_class IS NULL OR tool_class IN ('read', 'write', 'destructive')",
    )
    op.add_column(
        "mcp_catalog_entries",
        sa.Column("high_privilege", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("mcp_catalog_entries", "high_privilege")
    op.drop_constraint("ck_policy_permissions_tool_class", "policy_permissions", type_="check")
    op.drop_column("policy_permissions", "tool_class")
