"""Static expand/contract lint for Alembic revisions.

The database is upgraded in place by every replica at startup while old
replicas are still serving (see docs/content/operations/database.md), so an
Alembic ``upgrade()`` must be backward compatible with the previous release's
code: expand first, contract in a later release. This script inspects each
revision's ``upgrade()`` (and local helper functions it calls) with the AST
and rejects destructive/non-expand DDL unless the statement carries a
justified waiver comment.

This file is deliberately self-contained (standard library only, no repo
imports) so Dispatch/Ampy3 can copy it verbatim into ``scripts/migration_lint.py``
next to their ``alembic/versions/`` directory.

Usage:
    uv run python scripts/migration_lint.py
    uv run python scripts/migration_lint.py path/to/alembic/versions

Waiver syntax (line-scoped to the op call statement, trailing or directly
above it, no blank line between):

    # migration-lint: waive MIG001 -- the column was unused since 0001
    op.drop_column("agents", "legacy")

The Alembic ``op`` binding is resolved per revision, not assumed to be the
literal name ``op``: ``from alembic import op [as <alias>]``,
``import alembic.op as <alias>``, ``import alembic [as <alias>]`` (``<alias>.op``),
and simple assignments (``<alias> = op``) are all tracked. Operations on a
``with <op>.batch_alter_table(<table>) as <batch>:`` receiver (``<batch>.drop_column``,
``<batch>.alter_column``, ``<batch>.add_column``, ``<batch>.create_index``,
``<batch>.drop_constraint``) are checked under the same rules. A single
``alter_column`` call can raise several rules (rename + retype + NOT NULL);
each rule needs its own matching waiver.

``downgrade()`` is not linted: it is not executed during a rolling upgrade
and is already documented as an unsafe undo. Raw SQL in ``op.execute(...)``
is not parsed by this static check.
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

# Rule id -> rationale. Keep ids stable: committed waivers reference them.
RULES: dict[str, str] = {
    "MIG001": (
        "op.drop_column is contract-stage only; remove the code path, ship a "
        "release, then drop the column in a later revision"
    ),
    "MIG002": (
        "op.drop_table is contract-stage only; old replicas may still read/write "
        "the table during a rolling deploy"
    ),
    "MIG003": (
        "op.drop_constraint is contract-stage only; old code may still rely on "
        "the constraint during a rolling deploy"
    ),
    "MIG004": (
        "column type change in op.alter_column is not expand/contract safe; add "
        "a new column, backfill, switch reads/writes, then drop the old one"
    ),
    "MIG005": (
        "in-place column rename (op.alter_column new_column_name) is forbidden; "
        "renames are add + backfill + switch + drop in a later release"
    ),
    "MIG006": (
        "in-place table rename (op.rename_table) is forbidden; create the new "
        "table, dual-write/backfill, switch, then drop the old one later"
    ),
    "MIG007": (
        "tightening a column to NOT NULL (op.alter_column nullable=False) is "
        "contract-stage only; old replicas may still write NULL"
    ),
    "MIG008": (
        "op.add_column with nullable=False and no server default breaks old "
        "replicas' inserts; add it nullable or with a server default, backfill, "
        "then tighten in a later release"
    ),
    "MIG009": (
        "op.create_index on a pre-existing table must pass "
        "postgresql_concurrently=True inside 'with op.get_context().autocommit_block():' "
        "so it does not block writes; tables created in the same revision are exempt"
    ),
}

_PRAGMA_MARKER = "migration-lint:"
_PRAGMA_RE = re.compile(r"#\s*migration-lint:\s*waive\s+([A-Z0-9]+)\s+--\s*(.*)$")
_PLACEHOLDER_REASONS = {"todo", "tbd", "fixme", "..."}
_OP_ATTRS = {
    "drop_column",
    "drop_table",
    "drop_constraint",
    "alter_column",
    "rename_table",
    "add_column",
    "create_index",
    "create_table",
}


@dataclass(frozen=True)
class LintIssue:
    path: str
    line: int
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.code}: {self.message}"


@dataclass(frozen=True)
class _Waiver:
    line: int
    rule_id: str
    reason: str


def _literal_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_arg(call: ast.Call, position: int, keywords: tuple[str, ...]) -> ast.AST | None:
    for keyword in call.keywords:
        if keyword.arg in keywords:
            return keyword.value
    if len(call.args) > position:
        return call.args[position]
    return None


def _build_parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _enclosing_stmt(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.stmt | None:
    current: ast.AST = node
    while current in parents:
        current = parents[current]
        if isinstance(current, ast.stmt):
            return current
    return None


def _is_op_receiver(node: ast.AST, op_names: set[str], alembic_names: set[str]) -> bool:
    """True if *node* denotes the Alembic operations object ``op``."""
    if isinstance(node, ast.Name):
        return node.id in op_names
    if isinstance(node, ast.Attribute) and node.attr == "op":
        return isinstance(node.value, ast.Name) and node.value.id in alembic_names
    return False


def _is_autocommit_block(node: ast.AST, op_names: set[str], alembic_names: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr != "autocommit_block":
        return False
    inner = func.value
    if not isinstance(inner, ast.Call):
        return False
    inner_func = inner.func
    return (
        isinstance(inner_func, ast.Attribute)
        and inner_func.attr == "get_context"
        and _is_op_receiver(inner_func.value, op_names, alembic_names)
    )


def _inside_autocommit_block(
    call: ast.Call,
    parents: dict[ast.AST, ast.AST],
    op_names: set[str],
    alembic_names: set[str],
) -> bool:
    current: ast.AST = call
    while current in parents:
        current = parents[current]
        if isinstance(current, (ast.With, ast.AsyncWith)):
            for item in current.items:
                if _is_autocommit_block(item.context_expr, op_names, alembic_names):
                    return True
    return False


def _resolve_op_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Resolve ``op`` aliases from imports and simple assignments.

    Seeds ``{"op"}`` (the conventional Alembic template name) and adds names
    bound by ``from alembic import op [as x]``, ``import alembic.op as x``,
    ``import alembic [as x]``, and ``x = <op receiver>`` assignments anywhere
    in the file (iterated to a fixpoint for chained assignments).
    """
    op_names: set[str] = {"op"}
    alembic_names: set[str] = {"alembic"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "alembic":
            for alias in node.names:
                if alias.name == "op":
                    op_names.add(alias.asname or "op")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "alembic.op" and alias.asname:
                    op_names.add(alias.asname)
                elif alias.name == "alembic":
                    alembic_names.add(alias.asname or "alembic")
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                targets = [node.targets[0]]
                value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
                value = node.value
            else:
                continue
            if value is None or not _is_op_receiver(value, op_names, alembic_names):
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id not in op_names:
                    op_names.add(target.id)
                    changed = True
    return op_names, alembic_names


def _classify_call(
    call: ast.Call,
    parents: dict[ast.AST, ast.AST],
    op_names: set[str],
    alembic_names: set[str],
) -> tuple[str | None, str | None]:
    """Classify a call as an ``op`` operation or a batch operation.

    Returns ``(attr, batch_table)`` where ``batch_table`` is not ``None`` when
    the receiver is bound by ``with <op>.batch_alter_table(<table>) as <recv>:``
    (``"?"`` if the table argument is not a literal). ``(None, None)`` means
    the call is on neither receiver.
    """
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None, None
    receiver = func.value
    if _is_op_receiver(receiver, op_names, alembic_names):
        return func.attr, None
    if isinstance(receiver, ast.Name):
        current: ast.AST = call
        while current in parents:
            current = parents[current]
            if isinstance(current, (ast.With, ast.AsyncWith)):
                for item in current.items:
                    if not (
                        isinstance(item.optional_vars, ast.Name)
                        and item.optional_vars.id == receiver.id
                    ):
                        continue
                    ctx = item.context_expr
                    if not isinstance(ctx, ast.Call):
                        continue
                    ctx_func = ctx.func
                    if (
                        isinstance(ctx_func, ast.Attribute)
                        and ctx_func.attr == "batch_alter_table"
                        and _is_op_receiver(ctx_func.value, op_names, alembic_names)
                    ):
                        table = _literal_str(_call_arg(ctx, 0, ("table_name", "name")))
                        return func.attr, table or "?"
            if isinstance(current, ast.FunctionDef):
                break
    return None, None


def _collect_comments(source: str) -> dict[int, str]:
    comments: dict[int, str] = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            comments[token.start[0]] = token.string
    return comments


def _parse_pragmas(
    comments: dict[int, str], filename: str
) -> tuple[dict[int, list[_Waiver]], list[LintIssue]]:
    waivers_by_line: dict[int, list[_Waiver]] = {}
    issues: list[LintIssue] = []
    for line_no, comment in sorted(comments.items()):
        if _PRAGMA_MARKER not in comment:
            continue
        if comment.count(_PRAGMA_MARKER) != 1:
            issues.append(
                LintIssue(
                    filename,
                    line_no,
                    "WAIVER",
                    "malformed waiver pragma: use one '# migration-lint: waive "
                    "MIG001 -- reason' per line",
                )
            )
            continue
        match = _PRAGMA_RE.match(comment.strip())
        if match is None:
            issues.append(
                LintIssue(
                    filename,
                    line_no,
                    "WAIVER",
                    "malformed waiver pragma (expected '# migration-lint: waive "
                    "MIG001 -- reason' with a non-blank reason)",
                )
            )
            continue
        rule_id, reason = match.group(1), match.group(2).strip()
        if rule_id not in RULES:
            issues.append(
                LintIssue(filename, line_no, "WAIVER", f"unknown waiver rule id {rule_id!r}")
            )
            continue
        if not reason or not any(char.isalnum() for char in reason):
            issues.append(
                LintIssue(
                    filename,
                    line_no,
                    "WAIVER",
                    f"waiver for {rule_id} requires a non-blank reason after '--'",
                )
            )
            continue
        if reason.lower() in _PLACEHOLDER_REASONS:
            issues.append(
                LintIssue(
                    filename,
                    line_no,
                    "WAIVER",
                    f"waiver for {rule_id} reason {reason!r} is a placeholder; explain why",
                )
            )
            continue
        waivers_by_line.setdefault(line_no, []).append(_Waiver(line_no, rule_id, reason))
    return waivers_by_line, issues


def _leading_comment_lines(
    stmt: ast.stmt, lines: list[str], comments: dict[int, str]
) -> Iterator[int]:
    line_no = stmt.lineno - 1
    while line_no >= 1 and line_no in comments and lines[line_no - 1].strip().startswith("#"):
        yield line_no
        line_no -= 1


def _call_violations(
    attr: str,
    call: ast.Call,
    *,
    is_batch: bool,
    batch_table: str | None,
    tables_created: set[str],
    parents: dict[ast.AST, ast.AST],
    op_names: set[str],
    alembic_names: set[str],
) -> list[tuple[str, str]]:
    """Return every rule violation for one op/batch call (possibly several).

    For ``op`` calls the table/column arguments are positional as in the
    Alembic API. For batch calls (``b.<op>(...)`` inside
    ``batch_alter_table``) the table is implicit from the context manager and
    the first positional argument is the column/constraint/index name.
    """
    violations: list[tuple[str, str]] = []
    label = "batch" if is_batch else "op"

    def table_arg() -> str:
        if is_batch:
            return batch_table or "?"
        return _literal_str(_call_arg(call, 0, ("table_name",))) or "?"

    if attr == "drop_column":
        table = table_arg()
        if is_batch:
            column = _literal_str(_call_arg(call, 0, ("column_name",))) or "?"
        else:
            column = _literal_str(_call_arg(call, 1, ("column_name",))) or "?"
        violations.append(("MIG001", f"{label}.drop_column on {table}.{column}"))
    elif attr == "drop_table":
        table = table_arg()
        violations.append(("MIG002", f"{label}.drop_table on {table}"))
    elif attr == "drop_constraint":
        name = _literal_str(_call_arg(call, 0, ("constraint_name",))) or "?"
        violations.append(("MIG003", f"{label}.drop_constraint on {name}"))
    elif attr == "rename_table":
        old = _literal_str(_call_arg(call, 0, ("old_table_name",))) or "?"
        new = _literal_str(_call_arg(call, 1, ("new_table_name",))) or "?"
        violations.append(("MIG006", f"{label}.rename_table {old} -> {new}"))
    elif attr == "alter_column":
        table = table_arg()
        if is_batch:
            column = _literal_str(_call_arg(call, 0, ("column_name",))) or "?"
        else:
            column = _literal_str(_call_arg(call, 1, ("column_name",))) or "?"
        keyword_names = {keyword.arg for keyword in call.keywords}
        if "new_column_name" in keyword_names:
            violations.append(("MIG005", f"{label}.alter_column rename of {table}.{column}"))
        if "type_" in keyword_names or "type" in keyword_names:
            violations.append(("MIG004", f"{label}.alter_column type change on {table}.{column}"))
        for keyword in call.keywords:
            if (
                keyword.arg == "nullable"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is False
            ):
                violations.append(
                    ("MIG007", f"{label}.alter_column sets {table}.{column} NOT NULL")
                )
    elif attr == "add_column":
        if is_batch:
            column_node = (
                call.args[0]
                if call.args
                else next((kw.value for kw in call.keywords if kw.arg == "column"), None)
            )
        elif call.args and len(call.args) >= 2:
            column_node = call.args[1]
        else:
            column_node = next((kw.value for kw in call.keywords if kw.arg == "column"), None)
        if isinstance(column_node, ast.Call):
            nullable = next(
                (kw.value for kw in column_node.keywords if kw.arg == "nullable"),
                None,
            )
            if isinstance(nullable, ast.Constant) and nullable.value is False:
                server_default = next(
                    (kw.value for kw in column_node.keywords if kw.arg == "server_default"),
                    None,
                )
                if server_default is None or (
                    isinstance(server_default, ast.Constant)
                    and server_default.value in (None, False)
                ):
                    table = table_arg()
                    violations.append(
                        ("MIG008", f"{label}.add_column NOT NULL without server_default on {table}")
                    )
    elif attr == "create_index":
        if is_batch:
            table_literal = batch_table
            index_name = _literal_str(_call_arg(call, 0, ("index_name",))) or "?"
        else:
            table_literal = _literal_str(_call_arg(call, 1, ("table_name",)))
            index_name = _literal_str(_call_arg(call, 0, ("index_name",))) or "?"
        if table_literal is not None and table_literal in tables_created:
            return violations
        concurrent = any(
            keyword.arg == "postgresql_concurrently"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is True
            for keyword in call.keywords
        )
        if not (concurrent and _inside_autocommit_block(call, parents, op_names, alembic_names)):
            table_label = table_literal or "?"
            violations.append(
                (
                    "MIG009",
                    f"{label}.create_index {index_name} on pre-existing table {table_label} "
                    "without postgresql_concurrently=True in autocommit_block()",
                )
            )
    return violations


def lint_revision_source(source: str, filename: str = "<revision>") -> list[LintIssue]:
    try:
        tree = ast.parse(source, filename)
    except SyntaxError as exc:
        return [LintIssue(filename, exc.lineno or 1, "SYNTAX", f"could not parse revision: {exc}")]

    try:
        comments = _collect_comments(source)
    except tokenize.TokenError as exc:
        return [LintIssue(filename, 1, "SYNTAX", f"could not tokenize revision: {exc}")]
    lines = source.splitlines()

    module_functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    upgrade = module_functions.get("upgrade")
    if upgrade is None:
        return [LintIssue(filename, 1, "MIG000", "revision defines no upgrade() function")]

    # Collect op calls from upgrade() and local helper functions it calls.
    calls: list[ast.Call] = []
    seen_call_ids: set[int] = set()
    visited_functions: set[str] = set()

    def scan_function(function: ast.FunctionDef) -> None:
        if function.name in visited_functions:
            return
        visited_functions.add(function.name)
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            if id(node) not in seen_call_ids:
                seen_call_ids.add(id(node))
                calls.append(node)
            if isinstance(node.func, ast.Name) and node.func.id in module_functions:
                scan_function(module_functions[node.func.id])

    scan_function(upgrade)
    calls.sort(key=lambda call: (call.lineno, call.col_offset))

    parents = _build_parents(tree)
    op_names, alembic_names = _resolve_op_names(tree)
    tables_created: set[str] = set()
    for call in calls:
        attr, batch_table = _classify_call(call, parents, op_names, alembic_names)
        if attr == "create_table" and batch_table is None:
            table = _literal_str(_call_arg(call, 0, ("table_name", "name")))
            if table is not None:
                tables_created.add(table)

    waivers_by_line, issues = _parse_pragmas(comments, filename)

    statement_of: dict[int, ast.stmt] = {}
    statement_spans: list[tuple[ast.stmt, int, int]] = []
    for call in calls:
        stmt = _enclosing_stmt(call, parents)
        if stmt is not None and id(stmt) not in statement_of:
            statement_of[id(stmt)] = stmt
            statement_spans.append((stmt, stmt.lineno, stmt.end_lineno or stmt.lineno))

    def statement_for_waiver(line_no: int) -> ast.stmt | None:
        # A pure comment line attaches to the closest following statement whose
        # leading comment block contains it. This matters for ops nested in a
        # ``with`` block (batch_alter_table / autocommit_block), whose enclosing
        # With span also contains the waiver line but is not the op statement.
        if lines[line_no - 1].strip().startswith("#"):
            candidates = [
                stmt
                for stmt, _start, _end in statement_spans
                if line_no in set(_leading_comment_lines(stmt, lines, comments))
            ]
            if candidates:
                return min(candidates, key=lambda stmt: stmt.lineno)
        best: ast.stmt | None = None
        best_width = sys.maxsize
        for stmt, start, end in statement_spans:
            if start <= line_no <= end:
                width = end - start
                if width < best_width:
                    best = stmt
                    best_width = width
        if best is not None:
            return best
        for stmt, _start, _end in statement_spans:
            if line_no in set(_leading_comment_lines(stmt, lines, comments)):
                return stmt
        return None

    waivers: list[tuple[_Waiver, ast.stmt | None]] = []
    for line_no in sorted(waivers_by_line):
        for waiver in waivers_by_line[line_no]:
            waivers.append((waiver, statement_for_waiver(line_no)))

    used_waiver_ids: set[int] = set()
    for call in calls:
        attr, batch_table = _classify_call(call, parents, op_names, alembic_names)
        if attr not in _OP_ATTRS:
            continue
        violations = _call_violations(
            attr,
            call,
            is_batch=batch_table is not None,
            batch_table=batch_table,
            tables_created=tables_created,
            parents=parents,
            op_names=op_names,
            alembic_names=alembic_names,
        )
        stmt = _enclosing_stmt(call, parents)
        for rule_id, message in violations:
            matched_waiver: _Waiver | None = None
            if stmt is not None:
                for waiver, attached_stmt in waivers:
                    if id(waiver) in used_waiver_ids:
                        continue
                    if attached_stmt is stmt and waiver.rule_id == rule_id:
                        matched_waiver = waiver
                        break
            if matched_waiver is not None:
                used_waiver_ids.add(id(matched_waiver))
                continue
            rationale = RULES[rule_id]
            issues.append(LintIssue(filename, call.lineno, rule_id, f"{message} ({rationale})"))

    for waiver, attached_stmt in waivers:
        if id(waiver) in used_waiver_ids:
            continue
        location = (
            "does not match a flagged statement it is attached to"
            if attached_stmt is not None
            else "is not adjacent to a checked operation statement"
        )
        issues.append(
            LintIssue(
                filename,
                waiver.line,
                "WAIVER",
                f"stale/unused waiver for {waiver.rule_id}: {location}",
            )
        )

    issues.sort(key=lambda issue: (issue.line, issue.code))
    return issues


def lint_directory(versions_dir: Path) -> list[LintIssue]:
    versions_dir = Path(versions_dir)
    if not versions_dir.is_dir():
        raise FileNotFoundError(f"Alembic versions directory not found: {versions_dir}")
    issues: list[LintIssue] = []
    for path in sorted(versions_dir.glob("*.py")):
        if path.name.startswith("__"):
            continue
        source = path.read_text(encoding="utf-8")
        issues.extend(lint_revision_source(source, str(path)))
    return issues


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Static expand/contract lint for Alembic revisions."
    )
    parser.add_argument(
        "versions_dir",
        nargs="?",
        default=None,
        help="Alembic versions directory (default: <repo>/alembic/versions)",
    )
    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parents[1]
    versions_dir = (
        Path(args.versions_dir) if args.versions_dir else repo_root / "alembic" / "versions"
    )
    try:
        issues = lint_directory(versions_dir)
    except FileNotFoundError as exc:
        print(f"migration-lint: {exc}", file=sys.stderr)
        return 2
    for issue in issues:
        print(issue)
    if issues:
        print(f"migration-lint: {len(issues)} issue(s) found", file=sys.stderr)
        return 1
    print(f"migration-lint: OK ({versions_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
