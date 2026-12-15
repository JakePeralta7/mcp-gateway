"""HITL post-promotion re-check columns on catalog revisions (T25b)

Expand-only: adds hitl_recheck_status / hitl_recheck_at /
hitl_recheck_report to mcp_catalog_revisions. New rows default to
``pending`` with an empty report. Existing rows that were already
promoted before this migration cannot have a pre-promotion tool
capture, so they are backfilled to ``unavailable`` with a reason
report instead of a misleading permanent ``pending``; staged/rejected
rows stay ``pending`` (a later promote through the new code captures
and completes the re-check normally).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15 01:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

import json

_PRE_0007_UNAVAILABLE_REPORT = json.dumps(
    {
        "version": 1,
        "status": "unavailable",
        "reason": (
            "Revision was promoted before the HITL re-check existed "
            "(migration 0007); no pre-promotion tool capture was recorded."
        ),
        "captured_at": None,
        "completed_at": None,
        "mcps": [],
        "summary": {
            "affected_mcp_count": 0,
            "flagged_mcp_count": 0,
            "unavailable_mcp_count": 0,
            "dead_hitl_grant_count": 0,
            "new_tools_under_grants_count": 0,
        },
    }
).replace("'", "''")


def upgrade() -> None:
    op.add_column(
        "mcp_catalog_revisions",
        sa.Column(
            "hitl_recheck_status",
            sa.String(length=16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
    )
    op.add_column(
        "mcp_catalog_revisions",
        sa.Column("hitl_recheck_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "mcp_catalog_revisions",
        sa.Column(
            "hitl_recheck_report",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    # Rows promoted before the re-check existed have no capture to compare
    # against; record them unavailable with the reason rather than pending.
    op.execute(
        "UPDATE mcp_catalog_revisions "
        "SET hitl_recheck_status = 'unavailable', "
        f"hitl_recheck_report = '{_PRE_0007_UNAVAILABLE_REPORT}'::jsonb "
        "WHERE promoted_at IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("mcp_catalog_revisions", "hitl_recheck_report")
    op.drop_column("mcp_catalog_revisions", "hitl_recheck_at")
    op.drop_column("mcp_catalog_revisions", "hitl_recheck_status")
