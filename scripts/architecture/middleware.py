"""Static checks for middleware order and security policy registry."""

from __future__ import annotations

import ast
from pathlib import Path

from app.middleware.registry import METRICS_SKIP_PREFIXES, MIDDLEWARE_SPECS
from scripts.architecture._ast import (
    SOURCE_ROOT,
    call_names,
    class_module_path,
    defines_class,
    main_py_path,
    parse_file,
)

_VALID_TARGETS = {"app", "mcp"}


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
        path, class_name = class_module_path(source_root, spec.class_path)
        if not path.exists():
            violations.append(f"middleware class file is missing for {spec.class_path!r}")
            continue
        if not defines_class(parse_file(path), class_name):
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
        calls = call_names(parse_file(main_path))
        if "apply_middlewares" not in calls:
            violations.append("main.py does not apply middleware from the registry")
        for node in ast.walk(parse_file(main_path)):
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
        if "apply_agent_auth" not in call_names(parse_file(factory_path)):
            violations.append(
                "app_factory.py does not apply MCP sub-app middleware via "
                "apply_agent_auth() from the middleware registry"
            )

    return sorted(set(violations))
