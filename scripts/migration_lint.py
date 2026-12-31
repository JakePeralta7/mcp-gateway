"""Static expand/contract lint for mcp-gateway's Alembic revisions.

Shared AST rules (MIG001-MIG009), existence-guarded drops, waiver/exemption
parsing and the CLI live in the exact-pinned ``quoin_devtools.migration_lint``
package. The gateway keeps only its repository-owned configuration: the
default versions directory is anchored to the repository root, and disposition
of shipped revisions lives in ``alembic/migration_lint_exemptions.toml`` (plus
line-scoped waiver pragmas in individual revisions), never in edited revision
files.

Usage:
    uv run python scripts/migration_lint.py
    uv run python scripts/migration_lint.py path/to/alembic/versions
    uv run python scripts/migration_lint.py --repo-root path/to/repo
    uv run python scripts/migration_lint.py --exemptions path/to/registry.toml
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from quoin_devtools.migration_lint import (
    RULES,
    LintIssue,
    MigrationLintConfig,
    lint_directory,
    lint_repository,
    lint_revision_source,
)
from quoin_devtools.migration_lint import main as _shared_main

_REPO_ROOT = Path(__file__).resolve().parents[1]
GATEWAY_CONFIG = MigrationLintConfig(repo_root=_REPO_ROOT)

__all__ = [
    "GATEWAY_CONFIG",
    "RULES",
    "LintIssue",
    "MigrationLintConfig",
    "lint_directory",
    "lint_repository",
    "lint_revision_source",
    "main",
]


def _has_repo_root(args: Sequence[str]) -> bool:
    """Match the shared argparse parser's --repo-root detection semantics.

    Argparse accepts unambiguous long-option abbreviations (for example
    ``--repo``) and ``--option=value`` spellings, while ``--`` ends option
    parsing. Missing this would let a caller-supplied ``--repo`` fall through
    to the gateway's default versions directory.
    """
    for argument in args:
        if argument == "--":
            break
        if not argument.startswith("--"):
            continue
        option = argument.split("=", 1)[0]
        if len(option) > 2 and "--repo-root".startswith(option):
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    """Run the shared CLI with mcp-gateway's repo-root default versions directory."""
    args = list(sys.argv[1:] if argv is None else argv)
    if _has_repo_root(args):
        # Let the shared CLI resolve <repo_root>/alembic/versions and relative
        # --exemptions against the caller-supplied repo root.
        return _shared_main(args)
    # Keep the pre-migration behavior for explicit relative paths: resolve
    # them against the process cwd as given instead of absolutizing them, and
    # keep the default versions directory anchored at mcp-gateway's repo root.
    return _shared_main(
        ["--repo-root", ".", *args],
        default_versions_dir=GATEWAY_CONFIG.resolved_versions_dir,
    )


if __name__ == "__main__":
    raise SystemExit(main())
