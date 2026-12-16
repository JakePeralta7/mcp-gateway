"""Static checks for the Settings UI exposure boundary and docs ledger."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mcp_gateway.config import validate_config_snapshot
from mcp_gateway.config_registry import (
    CONFIG_SPECS,
    SECTION_LABELS,
    SECTION_ORDER,
    STATIC_DEFAULTS,
    UI_HIDDEN_KEYS,
    section_labels,
    sections,
)

DOCS_CONFIGURATION = (
    Path(__file__).resolve().parents[2] / "docs/content/operations/configuration.md"
)

# Deployment/bootstrap wiring that must stay out of the Settings editor.
EXPECTED_HIDDEN_KEYS = frozenset(
    {
        "audit_spool_dir",
        "ca_bundle_path",
        "ca_bundle_volume",
        "compose_project",
        "db_max_overflow",
        "db_pool_recycle_seconds",
        "db_pool_size",
        "db_pool_timeout_seconds",
        "db_statement_timeout_ms",
        "docker_socket",
        "frontend_mode",
        "host",
        "mcp_env_dir",
        "mcp_gateway_network",
        "mcp_egress_network",
        "mcp_proxied_network",
        "port",
        "setup_completed",
        "vite_dev_url",
        "web_dist_dir",
    }
)

EXPOSED_RUNTIME_KEYS = {
    "rbac_cache_ttl": ("tools-discovery", 30),
    "db_retry_max_attempts": ("database", 3),
    "db_retry_base_delay_ms": ("database", 100),
    "db_retry_max_delay_ms": ("database", 5000),
}


def test_ui_hidden_keys_are_deployment_wiring_only() -> None:
    assert UI_HIDDEN_KEYS == EXPECTED_HIDDEN_KEYS
    for key in EXPECTED_HIDDEN_KEYS:
        assert CONFIG_SPECS[key].ui_hidden is True
    # The spool cap is ordinary runtime tuning and stays editable.
    assert "audit_spool_max_mb" not in UI_HIDDEN_KEYS
    assert CONFIG_SPECS["audit_spool_max_mb"].ui_hidden is False


@pytest.mark.parametrize(("key", "expected"), EXPOSED_RUNTIME_KEYS.items())
def test_runtime_tuning_keys_are_exposed_in_settings_ui(
    key: str, expected: tuple[str, int]
) -> None:
    section, default = expected
    spec = CONFIG_SPECS[key]
    assert spec.ui_hidden is False
    assert spec.section == section
    assert spec.default == default
    assert STATIC_DEFAULTS[key] == default
    assert spec.minimum == 1
    assert spec.restart_required is False
    assert spec.secret is False
    assert spec.validate(default) == default
    with pytest.raises(ValueError, match=key):
        spec.validate(0)


def test_database_section_is_ordered_and_labelled() -> None:
    assert "database" in SECTION_ORDER
    assert SECTION_ORDER.index("database") > SECTION_ORDER.index("containers-resources")
    assert SECTION_ORDER.index("database") < SECTION_ORDER.index("security-approvals")
    assert SECTION_LABELS["database"] == "Database"
    assert section_labels()["database"] == "Database"
    visible = sections()
    assert "database" in visible
    assert visible.index("database") > visible.index("containers-resources")
    assert visible.index("database") < visible.index("security-approvals")
    for spec in CONFIG_SPECS.values():
        if not spec.ui_hidden:
            assert spec.section in SECTION_ORDER


@pytest.mark.parametrize("key", sorted(EXPOSED_RUNTIME_KEYS))
def test_exposed_runtime_tuning_bounds_reject_out_of_range(key: str) -> None:
    with pytest.raises(ValueError, match=key):
        validate_config_snapshot({key: 0})
    # Lower-bound value is accepted by the shared snapshot validator.
    validate_config_snapshot({key: 1})


def test_configuration_docs_list_hidden_and_exposed_keys_accurately() -> None:
    text = DOCS_CONFIGURATION.read_text(encoding="utf-8")
    marker = "## Deployment-only keys (hidden from Settings)"
    assert marker in text
    hidden_section = text.split(marker, 1)[1].split("\n## ", 1)[0]
    documented_hidden = {
        key for key in re.findall(r"^\| `([^`]+)` \|", hidden_section, re.M) if key in CONFIG_SPECS
    }
    assert documented_hidden == UI_HIDDEN_KEYS

    for key, (section, _default) in EXPOSED_RUNTIME_KEYS.items():
        assert f"`{key}`" in text
        assert key not in documented_hidden
        assert f"## Settings → {SECTION_LABELS[section]}" in text
