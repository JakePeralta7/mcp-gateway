"""Static guardrails for audit identity and operation registries.

Parses application source with :mod:`ast` and reports audit call sites that
could record a neutral ``system`` actor without an explicit, reviewed override.
Runs without Postgres, ClickHouse, or Docker so it can gate merges in CI.
"""

from __future__ import annotations

import ast
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"


def repo_root(root: Path) -> Path:
    """Return the repository root for either a repo root or a source-root argument."""
    if root.name == "mcp_gateway" and root.parent.name == "src":
        return root.parent.parent
    return root


def main_py_path(root: Path) -> Path:
    """Return ``main.py`` for a checker root argument.

    Checkers receive the source root (``src/mcp_gateway``), so ``main.py``
    sits directly under ``root``. A repository-root argument also resolves
    to ``src/mcp_gateway/main.py``. This replaces the erroneous
    ``repo_root(root) / "main.py"`` form, which pointed at a nonexistent
    ``<repo>/main.py`` and silently disabled the main.py checks.
    """
    nested = root / "src" / "mcp_gateway" / "main.py"
    if nested.parent.is_dir():
        return nested
    return root / "main.py"


_IDENTITY_DEPS = {"require_admin", "require_session", "current_user_or_admin"}
_AUDIT_ACTOR_KWARGS = {"actor_type", "actor_id", "actor_name"}
# Every MCP request passes through AgentAuthMiddleware, which binds the agent.
# hitl_approvals is only invoked from Gatekeeper.call_tool on that same path
# (its tool_approval_requested audit row uses the request-bound identity).
_MCP_IDENTITY_MODULES = {
    "proxy/gateway_server.py",
    "proxy/gatekeeper.py",
    "proxy/hitl_approvals.py",
}
# These entry points intentionally audit an identity other than the session actor.
_EXPLICIT_ACTOR_MODULES = {
    "api/admin_auth.py",
    "api/approvals.py",
    "auth/oidc_auth.py",
    # Operator CLI first-admin creation audits as the system bootstrap actor.
    "cli.py",
    "skills/http_catalog.py",
}


@dataclass(frozen=True)
class AuditCall:
    """One ``record_audit`` call site found in source."""

    module: str
    function: str
    line: int

    @property
    def function_key(self) -> tuple[str, str]:
        return self.module, self.function

    def __str__(self) -> str:
        return f"{self.module}:{self.line} ({self.function})"


@dataclass(frozen=True)
class AuditSourceGuard:
    """Result of scanning application source for audit identity coverage."""

    implicit_calls: tuple[AuditCall, ...]
    explicit_calls: tuple[AuditCall, ...]
    unbound_identity_calls: tuple[AuditCall, ...]
    unreviewed_override_calls: tuple[AuditCall, ...]


def _expr_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _expr_name(node.func)
    return None


def call_name(node: ast.Call) -> str | None:
    """Resolve the simple name of a call target for source-level checks."""
    return _expr_name(node.func)


def _module_key(dotted: str) -> str:
    prefix = "mcp_gateway."
    if dotted.startswith(prefix):
        dotted = dotted[len(prefix) :]
    return dotted.replace(".", "/") + ".py"


def _parse(root: Path) -> tuple[dict, dict, dict]:
    modules: dict[str, ast.Module] = {}
    functions: dict[tuple[str, str], ast.FunctionDef | ast.AsyncFunctionDef] = {}
    imports: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)

    for path in root.rglob("*.py"):
        module = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules[module] = tree
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions[(module, node.name)] = node
        for node in tree.body:
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            target_module = _module_key(node.module)
            for alias in node.names:
                if alias.name != "*":
                    imports[module][alias.asname or alias.name] = (target_module, alias.name)

    return modules, functions, imports


def _depends_targets(expr: ast.expr) -> set[str]:
    if not isinstance(expr, ast.Call) or call_name(expr) != "Depends" or not expr.args:
        return set()
    name = _expr_name(expr.args[0])
    return {name} if name else set()


def _dependency_list(keywords: list[ast.keyword]) -> set[str]:
    targets: set[str] = set()
    for keyword in keywords:
        if keyword.arg != "dependencies":
            continue
        if isinstance(keyword.value, (ast.List, ast.Tuple, ast.Set)):
            for item in keyword.value.elts:
                targets |= _depends_targets(item)
    return targets


def _router_identity_deps(tree: ast.Module) -> set[str]:
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "router" for target in node.targets
        ):
            continue
        if not isinstance(node.value, ast.Call) or call_name(node.value) != "APIRouter":
            continue
        return _dependency_list(node.value.keywords)
    return set()


def _is_route_handler(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and isinstance(decorator.func.value, ast.Name)
        and decorator.func.value.id == "router"
        for decorator in function.decorator_list
    )


def _route_identity_deps(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    targets: set[str] = set()
    for decorator in function.decorator_list:
        if isinstance(decorator, ast.Call):
            targets |= _dependency_list(decorator.keywords)
    defaults = list(function.args.defaults)
    defaults.extend(default for default in function.args.kw_defaults if default is not None)
    for default in defaults:
        targets |= _depends_targets(default)
    return targets


def _identity_roots(modules: dict, functions: dict) -> set[tuple[str, str]]:
    roots: set[tuple[str, str]] = set()
    for key, function in functions.items():
        module, _ = key
        if _route_identity_deps(function) & _IDENTITY_DEPS:
            roots.add(key)
        if (
            module in modules
            and _router_identity_deps(modules[module]) & _IDENTITY_DEPS
            and _is_route_handler(function)
        ):
            roots.add(key)
        if any(
            isinstance(node, ast.Call) and call_name(node) == "bind_audit_identity"
            for node in ast.walk(function)
        ):
            roots.add(key)
        if module in _MCP_IDENTITY_MODULES:
            roots.add(key)
    return roots


def _call_edges(functions: dict, imports: dict) -> dict[tuple[str, str], set[tuple[str, str]]]:
    edges: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for key, function in functions.items():
        module, _ = key
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            name = _expr_name(node.func)
            if name is None:
                continue
            target = imports[module].get(name)
            if target is None and (module, name) in functions:
                target = (module, name)
            if target is not None and target in functions:
                edges[key].add(target)
    return edges


def _reachable(roots: set[tuple[str, str]], edges: dict) -> set[tuple[str, str]]:
    seen = set(roots)
    queue = deque(roots)
    while queue:
        key = queue.popleft()
        for target in edges.get(key, ()):
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return seen


def _audit_calls(functions: dict, *, explicit: bool) -> tuple[AuditCall, ...]:
    calls: list[AuditCall] = []
    for (module, name), function in functions.items():
        for node in ast.walk(function):
            if not isinstance(node, ast.Call) or call_name(node) != "record_audit":
                continue
            overrides = {kw.arg for kw in node.keywords} & _AUDIT_ACTOR_KWARGS
            if bool(overrides) is explicit:
                calls.append(AuditCall(module, name, node.lineno))
    return tuple(sorted(calls, key=str))


def _assigned_operations(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Find literal values assigned to an ``operation`` variable in a function."""
    values: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            pairs = [(target, node.value) for target in node.targets]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            pairs = [(node.target, node.value)]
        else:
            continue
        for target, value in pairs:
            if isinstance(target, ast.Name) and target.id == "operation":
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    values.add(value.value)
            if isinstance(target, (ast.Tuple, ast.List)) and isinstance(
                value, (ast.Tuple, ast.List)
            ):
                for item, candidate in zip(target.elts, value.elts, strict=False):
                    if (
                        isinstance(item, ast.Name)
                        and item.id == "operation"
                        and isinstance(candidate, ast.Constant)
                        and isinstance(candidate.value, str)
                    ):
                        values.add(candidate.value)
    return values


def recorded_operations(root: Path) -> set[str]:
    """Collect literal operation names that flow into audit recording calls."""
    operations: set[str] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            assigned = _assigned_operations(function)
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                name = call_name(node)
                for keyword in node.keywords:
                    if keyword.arg != "operation":
                        continue
                    value = keyword.value
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        operations.add(value.value)
                    elif isinstance(value, ast.Name) and value.id == "operation":
                        operations.update(assigned)
                # Audit helper wrappers commonly pass the operation positionally,
                # after request/entity arguments that are not literals.
                is_helper = name is not None and (
                    name == "_audit"
                    or name.startswith("_audit_")
                    or name.endswith("_audit")
                    or name.endswith("_and_audit")
                )
                if is_helper:
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            operations.add(arg.value)
    return operations


def load_audit_source_guard(root: Path) -> AuditSourceGuard:
    """Scan application source and classify every audit call's identity path."""
    modules, functions, imports = _parse(root)
    reachable = _reachable(_identity_roots(modules, functions), _call_edges(functions, imports))
    implicit_calls = _audit_calls(functions, explicit=False)
    explicit_calls = _audit_calls(functions, explicit=True)

    unbound = tuple(call for call in implicit_calls if call.function_key not in reachable)
    unreviewed = tuple(
        call for call in explicit_calls if call.module not in _EXPLICIT_ACTOR_MODULES
    )
    return AuditSourceGuard(
        implicit_calls=implicit_calls,
        explicit_calls=explicit_calls,
        unbound_identity_calls=unbound,
        unreviewed_override_calls=unreviewed,
    )


def check_audit(root: Path | None = None) -> list[str]:
    """Return every audit registry or identity violation in application source."""
    from mcp_gateway.audit.schema import DATASETS, SUMMARY_KINDS, summary_for

    root = root or SOURCE_ROOT
    violations: list[str] = []

    recorded = recorded_operations(root)
    registered = set(DATASETS)
    missing = sorted(recorded - registered)
    unused = sorted(registered - recorded)
    if missing:
        violations.append(
            "unregistered audit operations: "
            + ", ".join(missing)
            + ". Add an EventSpec to mcp_gateway.audit.schema.DATASETS."
        )
    if unused:
        violations.append(
            "registered audit operations with no call site: "
            + ", ".join(unused)
            + ". Remove the EventSpec or record the operation."
        )

    guard = load_audit_source_guard(root)
    if guard.unbound_identity_calls:
        violations.append(
            "audit calls without explicit actor_* overrides must be reachable from an "
            "authenticated route or MCP entry point: "
            + ", ".join(str(call) for call in guard.unbound_identity_calls)
        )
    if guard.unreviewed_override_calls:
        violations.append(
            "explicit audit actor overrides are only allowed for login/logout, public "
            "approval/catalog, and system bootstrap entry points: "
            + ", ".join(str(call) for call in guard.unreviewed_override_calls)
        )

    for operation, spec in sorted(DATASETS.items()):
        summary = summary_for(spec)
        if summary.kind not in SUMMARY_KINDS:
            violations.append(
                f"audit operation {operation!r} uses unsupported summary kind "
                f"{summary.kind!r}; supported kinds: {', '.join(sorted(SUMMARY_KINDS))}."
            )
        if not spec.dataset or not spec.category or not spec.action or not spec.object_type:
            violations.append(
                f"audit operation {operation!r} has an incomplete EventSpec; dataset, "
                "category, action, and object_type are all required."
            )

    return sorted(violations)
