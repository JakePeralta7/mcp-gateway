"""Unit coverage for the ConfigStore settings-overlay plan.

The overlay decision (restart-required skipping, optional "" -> None,
Path coercion, applied-vs-desired tracking) used to live only inside the
DB-backed tests/e2e/test_config_core.py. These tests drive the pure plan
generator with a settings double so no database, Docker or process singleton is
needed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from mcp_gateway.config_store import ConfigError, ConfigStore, SettingsAssignment

_MASTER_KEY = b"0123456789abcdef0123456789abcdef"
_CONFIG_STORE_SOURCE = (
    Path(__file__).resolve().parents[2] / "src" / "mcp_gateway" / "config_store.py"
)


def _store(values: dict | None = None, secrets: dict | None = None) -> ConfigStore:
    store = ConfigStore(_MASTER_KEY)
    store._values = dict(values or {})
    store._secret_values = dict(secrets or {})
    return store


class _SettingsDouble:
    """Duck-typed stand-in for the process settings object.

    Unknown names read as "" (like an unset settings field), names in
    ``missing`` raise AttributeError, and every public write is recorded in
    ``writes`` instead of being applied.
    """

    def __init__(self, values: dict | None = None, missing: set[str] | None = None) -> None:
        object.__setattr__(self, "_values", dict(values or {}))
        object.__setattr__(self, "_missing", set(missing or ()))
        object.__setattr__(self, "writes", [])

    def __getattr__(self, name: str) -> object:
        missing = object.__getattribute__(self, "_missing")
        if name in missing:
            raise AttributeError(name)
        return object.__getattribute__(self, "_values").get(name, "")

    def __setattr__(self, name: str, value: object) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            self.writes.append((name, value))


def test_initial_overlay_applies_restart_required_value() -> None:
    store = _store({"public_base_url": "https://example.test"})
    target = _SettingsDouble()

    assignments = list(store._iter_settings_overlay(initial=True, target=target))

    assert ("public_base_url", "https://example.test") in [
        (assignment.key, assignment.value) for assignment in assignments
    ]


def test_reload_skips_restart_required_value() -> None:
    store = _store({"public_base_url": "https://example.test", "rbac_cache_ttl": 60})
    target = _SettingsDouble()

    keys = [
        assignment.key for assignment in store._iter_settings_overlay(initial=False, target=target)
    ]

    assert "rbac_cache_ttl" in keys
    assert "public_base_url" not in keys


def test_reload_skips_restart_required_secret() -> None:
    store = _store(secrets={"csrf_secret": "s3cr3t"})
    target = _SettingsDouble()

    initial_keys = [
        assignment.key for assignment in store._iter_settings_overlay(initial=True, target=target)
    ]
    reload_keys = [
        assignment.key for assignment in store._iter_settings_overlay(initial=False, target=target)
    ]

    assert "csrf_secret" in initial_keys
    assert "csrf_secret" not in reload_keys


def test_optional_empty_value_is_none_for_consumer_but_tracked_as_empty() -> None:
    store = _store({"ca_bundle_path": ""})
    target = _SettingsDouble()

    assignment = next(
        assignment
        for assignment in store._iter_settings_overlay(initial=True, target=target)
        if assignment.key == "ca_bundle_path"
    )

    assert isinstance(assignment, SettingsAssignment)
    assert assignment.value is None
    assert assignment.applied_value == ""


def test_path_typed_setting_is_coerced_only_for_the_consumer() -> None:
    store = _store({"web_dist_dir": "web/dist"})
    target = _SettingsDouble({"web_dist_dir": Path("web/dist")})

    assignment = next(
        assignment
        for assignment in store._iter_settings_overlay(initial=True, target=target)
        if assignment.key == "web_dist_dir"
    )

    assert assignment.value == Path("web/dist")
    assert isinstance(assignment.value, Path)
    assert assignment.applied_value == "web/dist"


def test_planning_does_not_mutate_the_target() -> None:
    store = _store({"rbac_cache_ttl": 60}, secrets={"csrf_secret": "s3cr3t"})
    target = _SettingsDouble()

    list(store._iter_settings_overlay(initial=True, target=target))

    assert target.writes == []


def test_unregistered_key_is_rejected() -> None:
    store = _store({"not_a_key": 1})
    target = _SettingsDouble()

    with pytest.raises(ConfigError, match="is not registered"):
        list(store._iter_settings_overlay(initial=True, target=target))


def test_registered_key_without_settings_field_is_rejected() -> None:
    store = _store({"rbac_cache_ttl": 60})
    target = _SettingsDouble(missing={"rbac_cache_ttl"})

    with pytest.raises(ConfigError, match="has no Settings field"):
        list(store._iter_settings_overlay(initial=True, target=target))


def test_apply_writes_plan_and_records_applied_state() -> None:
    store = _store(
        {"rbac_cache_ttl": 60, "ca_bundle_path": ""},
        secrets={"csrf_secret": "s3cr3t"},
    )
    target = _SettingsDouble()

    store._apply_to_settings(initial=True, target=target)

    assert ("csrf_secret", "s3cr3t") in target.writes
    assert ("rbac_cache_ttl", 60) in target.writes
    assert ("ca_bundle_path", None) in target.writes
    assert store._applied_secrets["csrf_secret"] == "s3cr3t"
    assert store._applied_values["rbac_cache_ttl"] == 60
    assert store._applied_values["ca_bundle_path"] == ""


def test_apply_keeps_restart_required_value_from_initial_load() -> None:
    store = _store({"public_base_url": "https://a"})
    target = _SettingsDouble({"public_base_url": "https://a"})
    store._apply_to_settings(initial=True, target=target)
    target.writes.clear()

    store._values["public_base_url"] = "https://b"
    store._apply_to_settings(initial=False, target=target)

    assert target.writes == []
    assert store._applied_values["public_base_url"] == "https://a"


def test_apply_writes_secrets_before_values() -> None:
    store = _store({"rbac_cache_ttl": 60}, secrets={"csrf_secret": "s3cr3t"})
    target = _SettingsDouble()

    store._apply_to_settings(initial=True, target=target)

    written_keys = [name for name, _ in target.writes]
    assert written_keys.index("csrf_secret") < written_keys.index("rbac_cache_ttl")


def test_only_the_settings_applier_calls_setattr() -> None:
    tree = ast.parse(_CONFIG_STORE_SOURCE.read_text(encoding="utf-8"))
    setattr_calls: dict[str, list[ast.Call]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        calls = [
            child
            for child in ast.walk(node)
            if isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "setattr"
        ]
        if calls:
            setattr_calls[node.name] = calls

    assert set(setattr_calls) == {"_apply_to_settings"}
    for call in setattr_calls["_apply_to_settings"]:
        first_argument = call.args[0]
        assert isinstance(first_argument, ast.Name)
        assert first_argument.id == "target"
