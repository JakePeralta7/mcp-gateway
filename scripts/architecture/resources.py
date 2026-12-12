"""Static checks for the revisioned-resource registry."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.db import channels
from mcp_gateway.db.revisioned import REVISIONED_RESOURCES
from scripts.architecture.audit import SOURCE_ROOT, main_py_path


def check_resources(root: Path | None = None) -> list[str]:
    """Return every revisioned-resource registry or wiring violation."""
    root = root or SOURCE_ROOT
    violations: list[str] = []

    for name, spec in REVISIONED_RESOURCES.items():
        columns = set(spec.state_model.__table__.columns.keys())
        if not {"id", "revision"} <= columns:
            violations.append(
                f"revisioned resource {name!r} state model "
                f"{spec.state_model.__tablename__!r} needs id and revision columns"
            )
        if not spec.channel:
            violations.append(f"revisioned resource {name!r} has no NOTIFY channel")

    declared_channels = {
        value
        for key, value in vars(channels).items()
        if key.isupper() and key.endswith("_CHANNEL") and isinstance(value, str)
    }
    spec_channels = [spec.channel for spec in REVISIONED_RESOURCES.values()]
    if len(spec_channels) != len(set(spec_channels)):
        violations.append("revisioned resources reuse a NOTIFY channel")
    if declared_channels != set(spec_channels):
        violations.append(
            "db/channels.py and REVISIONED_RESOURCES disagree: "
            f"channels={sorted(declared_channels)}, specs={sorted(set(spec_channels))}"
        )

    for path in root.rglob("*.py"):
        module = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "SELECT revision FROM" in node.value and module != "db/revisioned.py":
                    violations.append(
                        f"{module}:{node.lineno} hardcodes revision SQL; derive it from "
                        "RevisionedResourceSpec.revision_sql"
                    )
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            name = callee.id if isinstance(callee, ast.Name) else None
            if name == "ResourceNotifier" and module != "config_notifier.py":
                violations.append(
                    f"{module}:{node.lineno} constructs a ResourceNotifier outside the "
                    "revisioned-resource factory"
                )

    main_path = main_py_path(root)
    if not main_path.exists():
        violations.append(f"main.py is missing at {main_path}; resource gates cannot run")

    factory_path = root / "app_factory.py"
    if not factory_path.exists():
        violations.append(
            f"app_factory.py is missing at {factory_path}; "
            "resource_reloaders wiring cannot be verified"
        )
    else:
        tree = ast.parse(factory_path.read_text(encoding="utf-8"), filename=str(factory_path))
        referenced = {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        } | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        for registry_name in ("CATALOG_DOMAINS", "REVISIONED_RESOURCES"):
            if registry_name not in referenced:
                violations.append(
                    f"app_factory.py resource_reloaders do not derive from {registry_name}"
                )
        iterates_catalogs = any(
            isinstance(node, ast.For) and "CATALOG_DOMAINS" in ast.unparse(node.iter)
            for node in ast.walk(tree)
        ) or any(
            isinstance(node, ast.comprehension)
            and "CATALOG_DOMAINS" in ast.unparse(node.iter)
            for node in ast.walk(tree)
        )
        if not iterates_catalogs:
            violations.append(
                "app_factory.py does not build resource_reloaders by iterating CATALOG_DOMAINS"
            )
        assigns_reloaders = any(
            (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id == "resource_reloaders"
                    for t in node.targets
                )
            )
            or (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == "resource_reloaders"
            )
            for node in ast.walk(tree)
        )
        if not assigns_reloaders:
            violations.append("app_factory.py has no resource_reloaders mapping")

    return sorted(violations)
