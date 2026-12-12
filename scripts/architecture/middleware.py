"""Static checks for middleware order and security policy registry."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.middleware.registry import METRICS_SKIP_PREFIXES, MIDDLEWARE_SPECS
from scripts.architecture.audit import SOURCE_ROOT, main_py_path

_VALID_TARGETS = {"app", "mcp"}


def _module_file(root: Path, class_path: str) -> tuple[Path, str]:
    module_name, _, class_name = class_path.rpartition(".")
    relative = module_name.removeprefix("mcp_gateway.").split(".")
    path = root / Path(*relative).with_suffix(".py")
    return path, class_name


def _call_names(tree: ast.Module) -> set[str]:
    return {
        ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    }


def check_middleware(root: Path | None = None) -> list[str]:
    root = root or SOURCE_ROOT
    source_root = root
    violations: list[str] = []

    orders = [spec.order for spec in MIDDLEWARE_SPECS]
    if len(orders) != len(set(orders)):
        violations.append("middleware registry has duplicate priorities")
    names = [spec.name for spec in MIDDLEWARE_SPECS]
    if len(names) != len(set(names)):
        violations.append("middleware registry has duplicate names")

    targets = {spec.target for spec in MIDDLEWARE_SPECS}
    if not targets <= _VALID_TARGETS:
        violations.append(
            f"middleware registry has unknown targets: {sorted(targets - _VALID_TARGETS)}"
        )
    mcp_specs = [spec for spec in MIDDLEWARE_SPECS if spec.target == "mcp"]
    if len(mcp_specs) != 1:
        violations.append(
            "middleware registry must declare exactly one MCP-sub-app "
            f"(target='mcp') middleware, found {len(mcp_specs)}"
        )

    for spec in MIDDLEWARE_SPECS:
        path, class_name = _module_file(source_root, spec.class_path)
        if not path.exists():
            violations.append(f"middleware class file is missing for {spec.class_path!r}")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if not any(
            isinstance(node, ast.ClassDef) and node.name == class_name for node in tree.body
        ):
            violations.append(f"{spec.class_path!r} does not define {class_name}")

    metrics_path = source_root / "middleware" / "metrics.py"
    if not metrics_path.exists():
        violations.append(f"middleware/metrics.py is missing at {metrics_path}")
    else:
        metrics_source = metrics_path.read_text(encoding="utf-8")
        for prefix in METRICS_SKIP_PREFIXES:
            if f'"{prefix}"' in metrics_source or f"'{prefix}'" in metrics_source:
                violations.append(f"metrics.py duplicates skip prefix {prefix!r}")

    main_path = main_py_path(root)
    if not main_path.exists():
        violations.append(f"main.py is missing at {main_path}; middleware gates cannot run")
    else:
        main_tree = ast.parse(main_path.read_text(encoding="utf-8"), filename=str(main_path))
        calls = _call_names(main_tree)
        if "apply_middlewares" not in calls:
            violations.append("main.py does not apply middleware from the registry")
        for node in ast.walk(main_tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_middleware"
            ):
                violations.append(
                    f"main.py still adds middleware directly (line {node.lineno}); "
                    "use the middleware registry"
                )

    factory_path = source_root / "app_factory.py"
    if not factory_path.exists():
        violations.append(
            f"app_factory.py is missing at {factory_path}; "
            "MCP sub-app middleware wiring cannot be verified"
        )
    else:
        factory_tree = ast.parse(
            factory_path.read_text(encoding="utf-8"), filename=str(factory_path)
        )
        if "apply_agent_auth" not in _call_names(factory_tree):
            violations.append(
                "app_factory.py does not apply MCP sub-app middleware via "
                "apply_agent_auth() from the middleware registry"
            )

    return sorted(set(violations))
