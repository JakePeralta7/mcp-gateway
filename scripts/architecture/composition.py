"""Static completeness checks for the HTTP feature registry."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.composition import FRONTEND_LAST, MCP_FIRST, features
from scripts.architecture.audit import SOURCE_ROOT, repo_root


def _module_name(path: Path, root: Path) -> str:
    relative = path.relative_to(root).with_suffix("")
    return ".".join(("mcp_gateway", *relative.parts))


def _declares_router(path: Path) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        is_router = any(
            isinstance(target, ast.Name) and target.id == "router" for target in node.targets
        )
        if not is_router:
            continue
        if isinstance(node.value, ast.Call) and ast.unparse(node.value.func).endswith("APIRouter"):
            return True
    return False


def check_composition(root: Path | None = None) -> list[str]:
    root = root or SOURCE_ROOT
    source_root = root
    violations: list[str] = []

    registered = {spec.module for spec in features()}
    if len(registered) != len(features()):
        violations.append("composition registry has duplicate router modules")

    declared: set[str] = set()
    for path in source_root.rglob("*.py"):
        if path.name == "main.py" or "__pycache__" in path.parts:
            continue
        if _declares_router(path):
            declared.add(_module_name(path, source_root))

    for module in sorted(declared - registered):
        violations.append(f"router module {module!r} is not in the composition registry")
    for module in sorted(registered - declared):
        violations.append(f"composition registry names {module!r}, which declares no router")

    orders = [spec.order for spec in features()]
    if len(orders) != len(set(orders)):
        violations.append("composition registry has duplicate feature orders")

    sentinels = [spec.sentinel for spec in features() if spec.sentinel is not None]
    if sentinels.count(FRONTEND_LAST) != 1:
        violations.append("composition registry must have exactly one frontend_last sentinel")
    if MCP_FIRST == FRONTEND_LAST:
        violations.append("composition sentinels must be distinct")
    frontend = next((spec for spec in features() if spec.sentinel == FRONTEND_LAST), None)
    if frontend is not None and frontend.order != max(orders, default=0):
        violations.append("frontend_last feature must have the highest order")

    main_path = repo_root(root) / "main.py"
    if main_path.exists():
        main_tree = ast.parse(main_path.read_text(encoding="utf-8"), filename=str(main_path))
        calls = [
            ast.unparse(node.func) for node in ast.walk(main_tree) if isinstance(node, ast.Call)
        ]
        if "include_features" not in calls:
            violations.append("main.py does not build routes from include_features()")
        if "app.include_router" in calls:
            violations.append("main.py still includes routers directly")
        mount_lineno: int | None = None
        include_lineno: int | None = None
        for node in ast.walk(main_tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "insert"
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == 0
                and isinstance(node.args[1], ast.Call)
                and isinstance(node.args[1].func, ast.Name)
                and node.args[1].func.id == "Mount"
                and node.args[1].args
                and isinstance(node.args[1].args[0], ast.Constant)
                and node.args[1].args[0].value == "/mcp"
            ):
                mount_lineno = node.lineno
            if (
                isinstance(func, ast.Name)
                and func.id == "include_features"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "app"
            ):
                include_lineno = node.lineno
        if mount_lineno is None:
            violations.append("main.py no longer mounts the MCP transport at route index 0")
        elif include_lineno is not None and include_lineno < mount_lineno:
            violations.append("MCP mount must be inserted before registered features")

    return sorted(set(violations))
