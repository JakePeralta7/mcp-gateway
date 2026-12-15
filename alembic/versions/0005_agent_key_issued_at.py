"""Agent key issuance timestamp for rotation reminders (D9, T22a fix)

Expand-only: adds nullable agents.key_issued_at (when the current API key
was issued; set at creation and rotation so rotating a key restarts the
90-day reminder clock) and backfills existing rows from created_at -- the
only timestamp previously stored -- giving one basis for key age.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-15 00:00:00.000000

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
    op.add_column("agents", sa.Column("key_issued_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE agents SET key_issued_at = created_at WHERE key_issued_at IS NULL")


def downgrade() -> None:
    op.drop_column("agents", "key_issued_at")
