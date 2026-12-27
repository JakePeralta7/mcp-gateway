"""Static checks for auth and runtime strategy registries."""

from __future__ import annotations

import ast
from pathlib import Path

from app.auth.registry import (
    AUTH_STRATEGIES,
    GLOBAL_AUTH_MODES,
    agent_auth_types,
)
from app.config_registry import CONFIG_SPECS
from app.db.enums import AuthType
from app.mcps.runtime.registry import RUNTIME_ADAPTERS, RUNTIME_MODES
from scripts.architecture._ast import (
    SOURCE_ROOT,
    call_names,
    class_module_path,
    declares_class,
    main_py_path,
    parse_file,
)


def check_auth(root: Path | None = None) -> list[str]:
    root = root or SOURCE_ROOT
    source_root = root
    violations: list[str] = []

    persisted = frozenset(member.value for member in AuthType)
    if persisted != agent_auth_types():
        violations.append(
            "AUTH_STRATEGIES and AuthType disagree: "
            f"missing={sorted(persisted - agent_auth_types())}, "
            f"unknown={sorted(agent_auth_types() - persisted)}"
        )
    if set(CONFIG_SPECS["agent_auth_mode"].choices or ()) - GLOBAL_AUTH_MODES:
        violations.append("agent_auth_mode accepts a mode with no OAuth route policy")

    for name, factory in AUTH_STRATEGIES.items():
        if not callable(factory):
            violations.append(f"auth strategy {name!r} is not a factory callable")

    strategies_path = source_root / "proxy" / "auth_strategies.py"
    if not strategies_path.exists():
        violations.append(f"proxy/auth_strategies.py is missing at {strategies_path}")
    else:
        strategies_tree = parse_file(strategies_path)
        for node in ast.walk(strategies_tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "auth_type"
            ):
                violations.append("auth strategy factory contains a silent fallback")
                break
        used_names = {
            node.id for node in ast.walk(strategies_tree) if isinstance(node, ast.Name)
        } | {node.attr for node in ast.walk(strategies_tree) if isinstance(node, ast.Attribute)}
        if "AUTH_STRATEGIES" not in used_names:
            violations.append("auth strategy factory does not use the auth registry")

    main_path = main_py_path(root)
    if not main_path.exists():
        violations.append(f"main.py is missing at {main_path}; auth gates cannot run")

    http_routes_path = source_root / "http_routes.py"
    if not http_routes_path.exists():
        violations.append(
            f"http_routes.py is missing at {http_routes_path}; "
            "OAuth route gating cannot be verified"
        )
    else:
        calls = call_names(parse_file(http_routes_path))
        for helper in ("oauth_routes_enabled", "as_facade_enabled"):
            if helper not in calls:
                violations.append(f"http_routes.py does not use {helper}() from the auth registry")

    configured_modes = set(CONFIG_SPECS["container_runtime"].choices or ())
    if configured_modes != RUNTIME_MODES:
        violations.append(
            "RUNTIME_MODES and container_runtime choices disagree: "
            f"missing={sorted(configured_modes - RUNTIME_MODES)}, "
            f"unknown={sorted(RUNTIME_MODES - configured_modes)}"
        )
    for runtime, class_path in RUNTIME_ADAPTERS.items():
        path, class_name = class_module_path(source_root, class_path)
        if not declares_class(path, class_name):
            violations.append(f"runtime adapter {runtime!r} points to missing {class_path!r}")

    factory_path = source_root / "mcps" / "runtime" / "factory.py"
    if not factory_path.exists():
        violations.append(f"mcps/runtime/factory.py is missing at {factory_path}")
    else:
        factory_tree = parse_file(factory_path)
        factory_calls = call_names(factory_tree)
        if "resolve_runtime" not in factory_calls or "adapter_class_path" not in factory_calls:
            violations.append("runtime factory does not use the runtime registry")
        if any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "Unknown container runtime" in node.value
            for node in ast.walk(factory_tree)
        ):
            violations.append("runtime factory still contains an ad-hoc unknown-runtime error")

    return sorted(set(violations))
