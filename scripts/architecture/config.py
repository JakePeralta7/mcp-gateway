"""Static checks for config registry parity and metadata ownership."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from mcp_gateway.config_registry import (
    CONFIG_SPECS,
    SECRET_KEYS,
    SECTION_LABELS,
    SECTION_ORDER,
    STATIC_DEFAULTS,
    UI_HIDDEN_KEYS,
)
from scripts.architecture.audit import SOURCE_ROOT

UNKNOWN = object()
SETTINGS_ONLY_KEYS = frozenset({"database_url"})
API_METADATA_FIELDS = frozenset(
    {"section_label", "label", "order", "wizard_group", "visible_when", "optional"}
)


def _class_def(tree: ast.Module, name: str) -> ast.ClassDef | None:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    return None


def _annotation(annotation: ast.expr) -> str:
    text = ast.unparse(annotation)
    if "| None" in text or "None |" in text:
        text = text.replace("| None", "").replace("None |", "").strip()
    if text == "list[str]":
        return "string_list"
    return text


def _default(node: ast.expr | None) -> Any:
    if node is None:
        return UNKNOWN
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _default(node.operand)
        return -value if isinstance(value, (int, float)) else UNKNOWN
    if isinstance(node, ast.Call):
        func = ast.unparse(node.func)
        if func == "Path" and len(node.args) == 1:
            return _default(node.args[0])
        if func == "Field":
            for keyword in node.keywords:
                if keyword.arg == "default":
                    return _default(keyword.value)
                if keyword.arg == "default_factory" and isinstance(keyword.value, ast.Lambda):
                    return _default(keyword.value.body)
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [_default(item) for item in node.elts]
        return values if all(value is not UNKNOWN for value in values) else UNKNOWN
    return UNKNOWN


def check_config(root: Path | None = None) -> list[str]:
    """Return every config-registry parity or metadata violation."""
    root = root or SOURCE_ROOT
    violations: list[str] = []

    config_path = root / "config.py"
    tree = ast.parse(config_path.read_text(encoding="utf-8"), filename=str(config_path))
    settings = _class_def(tree, "Settings")
    if settings is None:
        return ["config.py has no Settings model"]

    fields: dict[str, tuple[str, Any]] = {}
    for node in settings.body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        fields[node.target.id] = (_annotation(node.annotation), _default(node.value))

    expected_keys = set(fields) - SETTINGS_ONLY_KEYS
    if set(CONFIG_SPECS) != expected_keys:
        violations.append(
            "CONFIG_SPECS and Settings.model_fields disagree: "
            f"missing={sorted(expected_keys - set(CONFIG_SPECS))}, "
            f"unknown={sorted(set(CONFIG_SPECS) - expected_keys)}"
        )

    type_map = {
        "string": "str",
        "int": "int",
        "float": "float",
        "bool": "bool",
        "enum": "str",
        "string_list": "string_list",
    }
    for key, spec in CONFIG_SPECS.items():
        if key in STATIC_DEFAULTS and spec.default != STATIC_DEFAULTS[key]:
            violations.append(
                f"config key {key!r} default {spec.default!r} differs from "
                f"STATIC_DEFAULTS {STATIC_DEFAULTS[key]!r}"
            )
        field = fields.get(key)
        if field is None:
            continue
        field_type, field_default = field
        expected_type = type_map.get(spec.type, spec.type)
        if spec.type == "string" and field_type in {"str", "Path"}:
            expected_type = field_type
        if field_type != expected_type:
            violations.append(
                f"config key {key!r} type {spec.type!r} does not match "
                f"Settings field type {field_type!r}"
            )
        if field_default is not UNKNOWN and field_default != spec.default:
            optional_match = spec.optional and field_default is None and spec.default == ""
            if not optional_match:
                violations.append(
                    f"config key {key!r} default {spec.default!r} differs from "
                    f"Settings default {field_default!r}"
                )
        if not spec.label:
            violations.append(f"config key {key!r} has no label")
        if spec.order <= 0:
            violations.append(f"config key {key!r} has no stable order")
        if spec.visible_when is not None:
            target = spec.visible_when.get("key")
            if target not in CONFIG_SPECS:
                violations.append(
                    f"config key {key!r} has visible_when for unknown key {target!r}"
                )
            elif CONFIG_SPECS[target].secret:
                violations.append(
                    f"config key {key!r} cannot depend on secret key {target!r}"
                )

    if set(STATIC_DEFAULTS) != set(CONFIG_SPECS):
        violations.append(
            "STATIC_DEFAULTS and CONFIG_SPECS disagree: "
            f"missing={sorted(set(CONFIG_SPECS) - set(STATIC_DEFAULTS))}, "
            f"unknown={sorted(set(STATIC_DEFAULTS) - set(CONFIG_SPECS))}"
        )
    if SECRET_KEYS != {key for key, spec in CONFIG_SPECS.items() if spec.secret}:
        violations.append("SECRET_KEYS is not derived from CONFIG_SPECS")
    if not UI_HIDDEN_KEYS <= set(CONFIG_SPECS):
        violations.append(
            f"UI_HIDDEN_KEYS has unknown keys: {sorted(UI_HIDDEN_KEYS - set(CONFIG_SPECS))}"
        )

    visible_sections = {spec.section for spec in CONFIG_SPECS.values() if not spec.ui_hidden}
    for section in sorted(visible_sections - set(SECTION_ORDER)):
        violations.append(f"visible config section {section!r} is not in SECTION_ORDER")
    for section in SECTION_ORDER:
        if section not in SECTION_LABELS:
            violations.append(f"SECTION_ORDER entry {section!r} has no label")
        if section not in visible_sections:
            violations.append(f"SECTION_ORDER entry {section!r} has no visible specs")

    config_api = root / "api" / "config.py"
    api_tree = ast.parse(config_api.read_text(encoding="utf-8"), filename=str(config_api))
    entry = _class_def(api_tree, "ConfigEntryOut")
    if entry is None:
        violations.append("api/config.py has no ConfigEntryOut model")
    else:
        present = {
            node.target.id
            for node in entry.body
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
        }
        if missing := sorted(API_METADATA_FIELDS - present):
            violations.append(f"ConfigEntryOut is missing metadata fields: {missing}")

    validate = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "validate_config_snapshot":
            validate = node
            break
    if validate is None:
        violations.append("config.py has no validate_config_snapshot()")
    else:
        source = ast.unparse(validate)
        if "spec.validate(" not in source or "CONFIG_SPECS" not in source:
            violations.append(
                "validate_config_snapshot must apply single-field rules from CONFIG_SPECS"
            )
        for node in ast.walk(validate):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.startswith("valid_"):
                        violations.append(
                            "validate_config_snapshot duplicates single-field validation "
                            f"in {target.id!r}"
                        )

    store_path = root / "config_store.py"
    store_tree = ast.parse(store_path.read_text(encoding="utf-8"), filename=str(store_path))
    for node in ast.walk(store_tree):
        if not isinstance(node, ast.If):
            continue
        if "hasattr(settings" not in ast.unparse(node.test):
            continue
        if any(isinstance(stmt, ast.Continue) for stmt in node.body):
            violations.append("config_store.py silently skips registry keys with hasattr(settings)")

    return sorted(set(violations))
