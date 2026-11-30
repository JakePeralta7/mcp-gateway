"""Static checks for middleware order and security policy registry."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.middleware.registry import (
    METRICS_SKIP_PREFIXES,
    MIDDLEWARE_SPECS,
    RATE_LIMIT_RULES,
    REQUIRED_RATE_LIMIT_ENDPOINTS,
)
from scripts.architecture.audit import SOURCE_ROOT, repo_root


def _module_file(root: Path, class_path: str) -> tuple[Path, str]:
    module_name, _, class_name = class_path.rpartition(".")
    relative = module_name.removeprefix("mcp_gateway.").split(".")
    path = root / Path(*relative).with_suffix(".py")
    return path, class_name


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

    covered = {rule.path for rule in RATE_LIMIT_RULES}
    if missing := sorted(REQUIRED_RATE_LIMIT_ENDPOINTS - covered):
        violations.append(f"rate-limit registry is missing: {missing}")
    if len(covered) != len(RATE_LIMIT_RULES):
        violations.append("rate-limit registry has duplicate paths")
    for rule in RATE_LIMIT_RULES:
        if rule.requests_per_window <= 0 or rule.window_seconds <= 0:
            violations.append(f"invalid rate-limit budget for {rule.path!r}")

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
    metrics_source = metrics_path.read_text(encoding="utf-8")
    for prefix in METRICS_SKIP_PREFIXES:
        if f'"{prefix}"' in metrics_source or f"'{prefix}'" in metrics_source:
            violations.append(f"metrics.py duplicates skip prefix {prefix!r}")

    main_path = repo_root(root) / "main.py"
    if main_path.exists():
        main_tree = ast.parse(main_path.read_text(encoding="utf-8"), filename=str(main_path))
        calls = [
            ast.unparse(node.func) for node in ast.walk(main_tree) if isinstance(node, ast.Call)
        ]
        if "apply_middlewares" not in calls:
            violations.append("main.py does not apply middleware from the registry")
        if "app.add_middleware" in calls:
            violations.append("main.py still adds middleware directly")

    return sorted(set(violations))
