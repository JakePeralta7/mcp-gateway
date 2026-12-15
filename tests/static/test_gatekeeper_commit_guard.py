"""Static guard (T62): the gatekeeper orchestration layer commits nothing.

The HITL approval lifecycle (create/wait/fail, with its three commit sites)
lives in ``HitlApprovalService`` (``proxy/hitl_approvals.py``). This guard
fails if a ``.commit()`` call -- on any receiver, so ``db.commit``,
``session.commit``, ``tx.commit`` and friends are all covered -- reappears in
``gatekeeper.py``, or if the lifecycle methods move back onto ``Gatekeeper``.
Service-free: AST only, like ``test_migration_heads``.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_GATEKEEPER = _REPO_ROOT / "src/mcp_gateway/proxy/gatekeeper.py"
_HITL_APPROVALS = _REPO_ROOT / "src/mcp_gateway/proxy/hitl_approvals.py"

_OLD_LIFECYCLE_METHODS = {
    "_create_hitl_approval",
    "_wait_for_hitl_approval",
    "_mark_approval_failed",
}
_SERVICE_METHODS = {"create_approval", "wait_for_approval", "mark_approval_failed"}


def _commit_call_lines(tree: ast.AST) -> list[int]:
    """Line numbers of every ``<anything>.commit(...)`` call in the tree."""
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "commit"
    ]


def _class_method_names(tree: ast.AST, class_name: str) -> set[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                child.name
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    raise AssertionError(f"class {class_name} not found")


def test_gatekeeper_has_no_commit_calls() -> None:
    tree = ast.parse(_GATEKEEPER.read_text(encoding="utf-8"))
    lines = _commit_call_lines(tree)
    assert lines == [], (
        "gatekeeper.py must not commit (orchestration only - RBAC/cache/quota); "
        f".commit() found at lines {lines}. Commits belong in HitlApprovalService "
        "(src/mcp_gateway/proxy/hitl_approvals.py)."
    )


def test_hitl_lifecycle_lives_in_service_not_gatekeeper() -> None:
    gatekeeper_tree = ast.parse(_GATEKEEPER.read_text(encoding="utf-8"))
    service_tree = ast.parse(_HITL_APPROVALS.read_text(encoding="utf-8"))

    # Positive control: the guard above is non-vacuous only if the extracted
    # service really does own the commit sites.
    assert _commit_call_lines(service_tree), (
        "hitl_approvals.py has no .commit() calls - extraction missing or guard vacuous"
    )

    gatekeeper_methods = _class_method_names(gatekeeper_tree, "Gatekeeper")
    assert not (_OLD_LIFECYCLE_METHODS & gatekeeper_methods), (
        "HITL lifecycle methods returned to Gatekeeper: "
        f"{sorted(_OLD_LIFECYCLE_METHODS & gatekeeper_methods)}"
    )

    service_methods = _class_method_names(service_tree, "HitlApprovalService")
    assert _SERVICE_METHODS <= service_methods, (
        f"HitlApprovalService is missing methods {_SERVICE_METHODS - service_methods}"
    )
