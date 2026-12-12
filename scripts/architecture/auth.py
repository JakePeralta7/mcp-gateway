"""Static checks for auth and runtime strategy registries."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.auth.registry import (
    AUTH_STRATEGIES,
    GLOBAL_AUTH_MODES,
    agent_auth_types,
)
from mcp_gateway.config_registry import CONFIG_SPECS
from mcp_gateway.db.enums import AuthType
from mcp_gateway.mcps.runtime.registry import RUNTIME_ADAPTERS, RUNTIME_MODES
from scripts.architecture.audit import SOURCE_ROOT, main_py_path


def _module_path(root: Path, class_path: str) -> tuple[Path, str]:
    module_name, _, class_name = class_path.rpartition(".")
    relative = module_name.removeprefix("mcp_gateway.").split(".")
    return root / Path(*relative).with_suffix(".py"), class_name


def _call_names(tree: ast.Module) -> set[str]:
    return {
        ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    }


def _defines_class(path: Path, class_name: str) -> bool:
    if not path.exists():
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return any(isinstance(node, ast.ClassDef) and node.name == class_name for node in tree.body)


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

    for name, class_path in AUTH_STRATEGIES.items():
        path, class_name = _module_path(source_root, class_path)
        if not _defines_class(path, class_name):
            violations.append(f"auth strategy {name!r} points to missing {class_path!r}")

    strategies_path = source_root / "proxy" / "auth_strategies.py"
    if not strategies_path.exists():
        violations.append(f"proxy/auth_strategies.py is missing at {strategies_path}")
    else:
        strategies_tree = ast.parse(
            strategies_path.read_text(encoding="utf-8"), filename=str(strategies_path)
        )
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
        } | {
            node.attr for node in ast.walk(strategies_tree) if isinstance(node, ast.Attribute)
        }
        if "strategy_class_path" not in used_names:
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
        routes_tree = ast.parse(
            http_routes_path.read_text(encoding="utf-8"), filename=str(http_routes_path)
        )
        calls = _call_names(routes_tree)
        for helper in ("oauth_routes_enabled", "as_facade_enabled"):
            if helper not in calls:
                violations.append(
                    f"http_routes.py does not use {helper}() from the auth registry"
                )

    configured_modes = set(CONFIG_SPECS["container_runtime"].choices or ())
    if configured_modes != RUNTIME_MODES:
        violations.append(
            "RUNTIME_MODES and container_runtime choices disagree: "
            f"missing={sorted(configured_modes - RUNTIME_MODES)}, "
            f"unknown={sorted(RUNTIME_MODES - configured_modes)}"
        )
    for runtime, class_path in RUNTIME_ADAPTERS.items():
        path, class_name = _module_path(source_root, class_path)
        if not _defines_class(path, class_name):
            violations.append(f"runtime adapter {runtime!r} points to missing {class_path!r}")

    factory_path = source_root / "mcps" / "runtime" / "factory.py"
    if not factory_path.exists():
        violations.append(f"mcps/runtime/factory.py is missing at {factory_path}")
    else:
        factory_tree = ast.parse(
            factory_path.read_text(encoding="utf-8"), filename=str(factory_path)
        )
        factory_calls = _call_names(factory_tree)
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
