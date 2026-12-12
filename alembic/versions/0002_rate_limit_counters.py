"""Rate-limit counters table

Adds the Postgres-backed fixed-window counters used by the shared auth rate
limiter and the per-agent tool-call quota. One row per (scope, key,
window_start); increments are atomic upserts so every replica counts against
the same budget and counters survive restarts.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12 00:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rate_limit_counters",
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("window_start", sa.BigInteger(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("scope", "key", "window_start"),
    )
    op.create_index(
        "ix_rate_limit_counters_scope_expires_at",
        "rate_limit_counters",
        ["scope", "expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_rate_limit_counters_scope_expires_at", table_name="rate_limit_counters")
    op.drop_table("rate_limit_counters")
