"""Static completeness checks for the HTTP feature registry."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.composition import FRONTEND_LAST, MCP_FIRST, features
from scripts.architecture.audit import SOURCE_ROOT, main_py_path

# The only direct route-registration calls permitted in main.py. Every entry
# must match exactly one call site; zero or multiple matches fail the check
# so this list cannot quietly become a junk drawer.
MAIN_PY_ALLOWLIST: tuple[dict[str, str], ...] = (
    {
        "call": "app.mount",
        "path": "/mcp",
        "reason": (
            "MCP transport mount must be registered before every application "
            "route (MCP_FIRST)"
        ),
    },
)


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


def _check_main_py(root: Path, violations: list[str]) -> None:
    main_path = main_py_path(root)
    if not main_path.exists():
        violations.append(
            f"main.py is missing at {main_path}; composition gates cannot run"
        )
        return
    main_tree = ast.parse(main_path.read_text(encoding="utf-8"), filename=str(main_path))

    mount_lineno: int | None = None
    include_lineno: int | None = None
    has_http_routes = False
    matched_allowlist: dict[int, int] = {}
    for node in ast.walk(main_tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = ast.unparse(func)
        if called == "include_features" and node.args and isinstance(node.args[0], ast.Name) \
                and node.args[0].id == "app":
            include_lineno = node.lineno
        if called == "register_http_routes":
            has_http_routes = True
        if not isinstance(func, ast.Attribute):
            continue
        attr = func.attr
        if attr == "include_router":
            violations.append(
                f"main.py still includes routers directly (line {node.lineno}); "
                "use include_features()"
            )
        elif attr == "add_route":
            violations.append(
                f"main.py still registers routes directly via add_route "
                f"(line {node.lineno}); use http_routes.register_http_routes()"
            )
        elif attr == "mount":
            path_arg = (
                node.args[0].value
                if node.args and isinstance(node.args[0], ast.Constant)
                else None
            )
            matched = False
            for index, entry in enumerate(MAIN_PY_ALLOWLIST):
                if called == entry["call"] and path_arg == entry["path"]:
                    matched = True
                    matched_allowlist[index] = matched_allowlist.get(index, 0) + 1
                    mount_lineno = node.lineno
            if not matched:
                violations.append(
                    f"main.py mounts routes directly (line {node.lineno}); "
                    "only the allow-listed MCP mount is permitted"
                )
        elif attr in {"insert", "append"}:
            receiver = ast.unparse(func.value)
            if receiver == "routes" or receiver.endswith(".routes") or ".routes" in receiver:
                violations.append(
                    f"main.py mutates the route list directly (line {node.lineno}); "
                    "mount/include via the registries instead"
                )

    for index, entry in enumerate(MAIN_PY_ALLOWLIST):
        matches = matched_allowlist.get(index, 0)
        if matches == 0:
            violations.append(
                f"main.py allow-list entry {entry['call']}({entry['path']!r}) "
                f"({entry['reason']}) matched no call site; remove it"
            )
        elif matches > 1:
            violations.append(
                f"main.py allow-list entry {entry['call']}({entry['path']!r}) "
                f"({entry['reason']}) matched {matches} call sites; exactly one permitted"
            )

    if include_lineno is None:
        violations.append("main.py does not build routes from include_features()")
    if not has_http_routes:
        violations.append(
            "main.py does not register /metrics and OAuth routes via "
            "http_routes.register_http_routes()"
        )
    if mount_lineno is None:
        violations.append(
            "main.py no longer mounts the MCP transport before every application route"
        )
    elif include_lineno is not None and include_lineno < mount_lineno:
        violations.append("MCP mount must be registered before included features")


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

    _check_main_py(root, violations)

    return sorted(set(violations))
