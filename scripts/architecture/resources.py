"""Static checks for the revisioned-resource registry."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.config_notifier import notifiers
from mcp_gateway.db import channels
from mcp_gateway.db.revisioned import REVISIONED_RESOURCES
from scripts.architecture.audit import SOURCE_ROOT


def _module_path(module: str) -> Path:
    return SOURCE_ROOT / module


def check_resources(root: Path | None = None) -> list[str]:
    """Return every revisioned-resource registry or wiring violation."""
    root = root or SOURCE_ROOT
    violations: list[str] = []

    if set(notifiers) != set(REVISIONED_RESOURCES):
        violations.append(
            "notifier instances do not match REVISIONED_RESOURCES: "
            f"registry={sorted(REVISIONED_RESOURCES)}, notifiers={sorted(notifiers)}"
        )

    for name, spec in REVISIONED_RESOURCES.items():
        columns = set(spec.state_model.__table__.columns.keys())
        if not {"id", "revision"} <= columns:
            violations.append(
                f"revisioned resource {name!r} state model "
                f"{spec.state_model.__tablename__!r} needs id and revision columns"
            )
        expected_sql = (
            f"SELECT revision FROM {spec.state_model.__tablename__} WHERE id = {spec.state_id}"
        )
        notifier = notifiers.get(name)
        if notifier is not None and notifier._revision_sql != expected_sql:
            violations.append(
                f"revisioned resource {name!r} poller SQL does not match its state model; "
                f"expected {expected_sql!r}"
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

    main_path = _module_path("main.py")
    tree = ast.parse(main_path.read_text(encoding="utf-8"), filename=str(main_path))
    reloaders: set[str] | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "resource_reloaders" for t in node.targets):
            continue
        if isinstance(node.value, ast.Dict):
            reloaders = {
                key.value
                for key in node.value.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
    if reloaders is None:
        violations.append("main.py has no resource_reloaders mapping")
    elif reloaders != set(REVISIONED_RESOURCES):
        violations.append(
            "main.py resource_reloaders does not cover every revisioned resource: "
            f"registry={sorted(REVISIONED_RESOURCES)}, reloaders={sorted(reloaders)}"
        )

    return sorted(violations)
