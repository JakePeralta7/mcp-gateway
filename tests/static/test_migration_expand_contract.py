"""Service-free guard: Alembic revisions follow expand/contract discipline.

Exercises ``scripts/migration_lint.py`` (a thin wrapper over the shared
``quoin_devtools.migration_lint`` rules) on tmp_path revision fixtures
(mutation proof) and checks the repository's real ``alembic/versions`` tree
passes untouched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.migration_lint import LintIssue, lint_directory, lint_revision_source

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REAL_VERSIONS = _REPO_ROOT / "alembic" / "versions"

_HEADER = """from __future__ import annotations

from alembic import op

revision = "0001"
down_revision = None
"""


def _write_revision(tmp_path: Path, body: str) -> Path:
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    path = versions / "0001_test_revision.py"
    path.write_text(_HEADER + "\n" + body, encoding="utf-8")
    return versions


def _lint_fixture(tmp_path: Path, body: str) -> list[LintIssue]:
    versions = _write_revision(tmp_path, body)
    return lint_directory(versions)


def _codes(issues: list[LintIssue]) -> list[str]:
    return [issue.code for issue in issues]


def test_current_tree_passes_untouched() -> None:
    revisions = sorted(_REAL_VERSIONS.glob("[0-9]*.py"))
    assert revisions, "expected at least one Alembic revision"
    assert lint_directory(_REAL_VERSIONS) == []


def test_naked_drop_column_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    op.drop_column("agents", "legacy")
""",
    )
    assert _codes(issues) == ["MIG001"]
    assert "op.drop_column" in issues[0].message


def test_naked_create_index_on_existing_table_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    op.create_index("ix_agents_legacy", "agents", ["legacy"], unique=False)
""",
    )
    assert _codes(issues) == ["MIG009"]
    assert "pre-existing table agents" in issues[0].message


def test_create_index_needs_both_concurrently_and_autocommit_block(tmp_path: Path) -> None:
    concurrent_only = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    op.create_index(
        "ix_agents_legacy",
        "agents",
        ["legacy"],
        unique=False,
        postgresql_concurrently=True,
    )
""",
    )
    assert _codes(concurrent_only) == ["MIG009"]

    autocommit_only = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index("ix_agents_legacy", "agents", ["legacy"], unique=False)
""",
    )
    assert _codes(autocommit_only) == ["MIG009"]


def test_valid_concurrent_index_in_autocommit_block_passes(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_agents_legacy",
            "agents",
            ["legacy"],
            unique=False,
            postgresql_concurrently=True,
        )
""",
    )
    assert issues == []


def test_create_index_on_same_revision_created_table_is_exempt(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    op.create_table(
        "new_table",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_new_table_created", "new_table", ["created"], unique=False)
""",
    )
    assert issues == []


def test_waiver_with_reason_passes(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    # migration-lint: waive MIG001 -- column confirmed unused by all shipped code
    op.drop_column("agents", "legacy")
""",
    )
    assert issues == []


def test_trailing_waiver_with_reason_passes(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    op.drop_column("agents", "legacy")  # migration-lint: waive MIG001 -- unused column
""",
    )
    assert issues == []


def test_waiver_with_blank_reason_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    # migration-lint: waive MIG001 --
    op.drop_column("agents", "legacy")
""",
    )
    assert _codes(issues) == ["WAIVER", "MIG001"]


def test_waiver_with_whitespace_only_reason_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    # migration-lint: waive MIG001 -- \t
    op.drop_column("agents", "legacy")
""",
    )
    assert _codes(issues) == ["WAIVER", "MIG001"]


def test_waiver_with_unknown_rule_or_bad_syntax_fails(tmp_path: Path) -> None:
    unknown = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    # migration-lint: waive MIG999 -- hypothetical reason
    op.drop_column("agents", "legacy")
""",
    )
    assert _codes(unknown) == ["WAIVER", "MIG001"]

    malformed = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    # migration-lint: waive MIG001 because I said so
    op.drop_column("agents", "legacy")
""",
    )
    assert _codes(malformed) == ["WAIVER", "MIG001"]


def test_stale_waiver_on_clean_statement_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    # migration-lint: waive MIG001 -- leftover waiver for a non-destructive op
    op.add_column("agents", sa.Column("note", sa.String(length=100), nullable=True))
""",
    )
    assert _codes(issues) == ["WAIVER"]


@pytest.mark.parametrize(
    ("body", "expected_code"),
    [
        (
            """
def upgrade() -> None:
    op.drop_table("legacy_table")
""",
            "MIG002",
        ),
        (
            """
def upgrade() -> None:
    op.drop_constraint("ck_old", "agents", type_="check")
""",
            "MIG003",
        ),
        (
            """
import sqlalchemy as sa

def upgrade() -> None:
    op.alter_column("agents", "name", type_=sa.String(length=200))
""",
            "MIG004",
        ),
        (
            """
def upgrade() -> None:
    op.alter_column("agents", "name", new_column_name="display_name")
""",
            "MIG005",
        ),
        (
            """
def upgrade() -> None:
    op.rename_table("agents", "agent_accounts")
""",
            "MIG006",
        ),
        (
            """
def upgrade() -> None:
    op.alter_column("agents", "note", nullable=False)
""",
            "MIG007",
        ),
        (
            """
import sqlalchemy as sa

def upgrade() -> None:
    op.add_column("agents", sa.Column("required", sa.String(length=20), nullable=False))
""",
            "MIG008",
        ),
    ],
)
def test_forbidden_expand_contract_operations_fail(
    tmp_path: Path, body: str, expected_code: str
) -> None:
    issues = _lint_fixture(tmp_path, body)
    assert _codes(issues) == [expected_code]


def test_add_column_not_null_with_server_default_passes(tmp_path: Path) -> None:
    source = """
from __future__ import annotations

import sqlalchemy as sa

from alembic import op


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column("mode", sa.String(length=16), server_default=sa.text("'a'"), nullable=False),
    )
"""
    assert lint_revision_source(source, "0008_test.py") == []


def test_downgrade_is_out_of_scope(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    op.execute("SELECT 1")


def downgrade() -> None:
    op.drop_column("agents", "legacy")
""",
    )
    assert issues == []


def test_helper_function_calls_are_checked(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def _drop_legacy() -> None:
    op.drop_column("agents", "legacy")


def upgrade() -> None:
    _drop_legacy()
""",
    )
    assert _codes(issues) == ["MIG001"]


def test_aliased_op_import_is_checked(tmp_path: Path) -> None:
    source = """
from __future__ import annotations

from alembic import op as aop

revision = "0001"
down_revision = None


def upgrade() -> None:
    aop.drop_column("agents", "legacy")
"""
    assert _codes(lint_revision_source(source, "0001_test.py")) == ["MIG001"]


def test_op_assignment_alias_is_checked(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    ops = op
    ops.drop_table("legacy_table")
""",
    )
    assert _codes(issues) == ["MIG002"]


def test_import_alembic_op_as_alias_is_checked() -> None:
    source = """
from __future__ import annotations

import alembic.op as aop


def upgrade() -> None:
    aop.drop_column("agents", "legacy")
"""
    assert _codes(lint_revision_source(source, "0001_test.py")) == ["MIG001"]


def test_aliased_op_concurrent_index_in_autocommit_block_passes() -> None:
    source = """
from __future__ import annotations

from alembic import op as aop


def upgrade() -> None:
    with aop.get_context().autocommit_block():
        aop.create_index(
            "ix_agents_legacy",
            "agents",
            ["legacy"],
            unique=False,
            postgresql_concurrently=True,
        )
"""
    assert lint_revision_source(source, "0001_test.py") == []


def test_batch_drop_column_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    with op.batch_alter_table("agents") as b:
        b.drop_column("legacy")
""",
    )
    assert _codes(issues) == ["MIG001"]
    assert "batch.drop_column on agents.legacy" in issues[0].message


def test_batch_create_index_on_preexisting_table_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    with op.batch_alter_table("agents") as batch_op:
        batch_op.create_index("ix_agents_legacy", ["legacy"], unique=False)
""",
    )
    assert _codes(issues) == ["MIG009"]


def test_batch_alter_column_reports_each_rule(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    with op.batch_alter_table("agents") as b:
        b.alter_column("name", type_=sa.String(length=9), nullable=False)
""",
    )
    assert _codes(issues) == ["MIG004", "MIG007"]


def test_batch_waiver_with_reason_passes(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
def upgrade() -> None:
    with op.batch_alter_table("agents") as b:
        # migration-lint: waive MIG001 -- batch drop justified by contract stage
        b.drop_column("legacy")
""",
    )
    assert issues == []


def test_batch_add_column_not_null_without_default_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    with op.batch_alter_table("agents") as b:
        b.add_column(sa.Column("required", sa.String(length=20), nullable=False))
""",
    )
    assert _codes(issues) == ["MIG008"]


def test_rename_and_retype_waived_only_for_rename_still_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    # migration-lint: waive MIG005 -- rename justified here
    op.alter_column(
        "agents", "name", new_column_name="display_name", type_=sa.String(length=200)
    )
""",
    )
    assert _codes(issues) == ["MIG004"]


def test_rename_and_retype_waived_for_both_rules_passes(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    # migration-lint: waive MIG005 -- rename justified here
    # migration-lint: waive MIG004 -- retype justified here
    op.alter_column(
        "agents", "name", new_column_name="display_name", type_=sa.String(length=200)
    )
""",
    )
    assert issues == []


def test_type_and_nullable_waived_only_for_type_still_fails(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    # migration-lint: waive MIG004 -- retype justified here
    op.alter_column("agents", "name", type_=sa.String(length=200), nullable=False)
""",
    )
    assert _codes(issues) == ["MIG007"]


def test_alter_column_all_three_rules_reported_without_waivers(tmp_path: Path) -> None:
    issues = _lint_fixture(
        tmp_path,
        """
import sqlalchemy as sa

def upgrade() -> None:
    op.alter_column(
        "agents",
        "name",
        new_column_name="display_name",
        type_=sa.String(length=200),
        nullable=False,
    )
""",
    )
    assert _codes(issues) == ["MIG004", "MIG005", "MIG007"]
