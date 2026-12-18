"""Parity between the Settings model and the configuration registry.

Settings is the typed runtime object; CONFIG_SPECS is the DB/UI contract and
STATIC_DEFAULTS its seed values. The audit (mcp-gateway-code-reuse F3) found every
default declared twice with no guard, so drift was silent. These tests are the guard.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp_gateway.config import Settings
from mcp_gateway.config_registry import CONFIG_SPECS, SECRET_KEYS, STATIC_DEFAULTS

# Bootstrap wiring, not runtime configuration: supplied by the environment at
# import and deliberately absent from the registry.
BOOTSTRAP_ONLY_FIELDS = frozenset({"database_url"})

# The registry's _spec() coerces a None default to the string fallback "", while
# Settings keeps None for "unset" on these optional deployment paths.
OPTIONAL_UNSET_AS_EMPTY = frozenset({"ca_bundle_path", "ca_bundle_volume", "compose_project"})
# Settings types the frontend directory as Path; the registry stores the same
# value as a string.
PATH_VALUED = frozenset({"web_dist_dir"})


def _settings() -> Settings:
    return Settings(_env_file=None)


def _same_default(key: str, value: Any) -> Any:
    if key in OPTIONAL_UNSET_AS_EMPTY and value is None:
        return ""
    if key in PATH_VALUED and isinstance(value, Path):
        return value.as_posix()
    return value


def test_registry_covers_every_settings_field_except_bootstrap_only() -> None:
    fields = set(Settings.model_fields)
    assert BOOTSTRAP_ONLY_FIELDS == {"database_url"}
    assert BOOTSTRAP_ONLY_FIELDS <= fields
    assert set(CONFIG_SPECS) == fields - BOOTSTRAP_ONLY_FIELDS
    assert not BOOTSTRAP_ONLY_FIELDS & set(CONFIG_SPECS)


def test_static_defaults_are_exactly_the_registry_keys() -> None:
    assert set(STATIC_DEFAULTS) == set(CONFIG_SPECS)


def test_registry_defaults_equal_settings_defaults() -> None:
    settings = _settings()
    mismatches = {
        key: (getattr(settings, key), spec.default)
        for key, spec in CONFIG_SPECS.items()
        if _same_default(key, getattr(settings, key)) != _same_default(key, spec.default)
    }
    assert mismatches == {}


def test_normalization_exceptions_are_still_needed_and_narrow() -> None:
    settings = _settings()
    for key in OPTIONAL_UNSET_AS_EMPTY:
        assert getattr(settings, key) is None
        assert CONFIG_SPECS[key].default == ""
    for key in PATH_VALUED:
        assert isinstance(getattr(settings, key), Path)
        assert CONFIG_SPECS[key].default == getattr(settings, key).as_posix()
    assert OPTIONAL_UNSET_AS_EMPTY.isdisjoint(PATH_VALUED)


def test_secret_keys_are_registered_and_empty_by_default() -> None:
    settings = _settings()
    assert SECRET_KEYS == {key for key, spec in CONFIG_SPECS.items() if spec.secret}
    for key in SECRET_KEYS:
        assert key in Settings.model_fields
        assert CONFIG_SPECS[key].type == "string"
        assert CONFIG_SPECS[key].default == ""
        assert getattr(settings, key) == ""
