"""Add groups / teams and workspace sharing via groups

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-19 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "groups",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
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
        sa.UniqueConstraint("name"),
        sa.UniqueConstraint("slug"),
    )
    op.create_table(
        "workspace_groups",
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id", "group_id"),
    )
    op.create_index(
        op.f("ix_workspace_groups_workspace_id"),
        "workspace_groups",
        ["workspace_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workspace_groups_group_id"),
        "workspace_groups",
        ["group_id"],
        unique=False,
    )
    op.create_table(
        "group_members",
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("group_id", "user_id"),
    )
    op.create_index(
        op.f("ix_group_members_group_id"), "group_members", ["group_id"], unique=False
    )
    op.create_index(
        op.f("ix_group_members_user_id"), "group_members", ["user_id"], unique=False
    )
    op.add_column(
        "workspace_members",
        sa.Column("source_group_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        op.f("ix_workspace_members_source_group_id"),
        "workspace_members",
        ["source_group_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_workspace_members_source_group_id",
        "workspace_members",
        "groups",
        ["source_group_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_workspace_members_source_group_id", "workspace_members", type_="foreignkey"
    )
    op.drop_index(op.f("ix_workspace_members_source_group_id"), table_name="workspace_members")
    op.drop_column("workspace_members", "source_group_id")
    op.drop_index(op.f("ix_group_members_user_id"), table_name="group_members")
    op.drop_index(op.f("ix_group_members_group_id"), table_name="group_members")
    op.drop_table("group_members")
    op.drop_index(op.f("ix_workspace_groups_group_id"), table_name="workspace_groups")
    op.drop_index(op.f("ix_workspace_groups_workspace_id"), table_name="workspace_groups")
    op.drop_table("workspace_groups")
    op.drop_table("groups")
