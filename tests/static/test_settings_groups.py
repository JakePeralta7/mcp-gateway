"""Registry/API metadata for the grouped Settings UI.

Every visible key must belong to exactly one declared group in its section,
advanced groups must not hide mode-required keys, and the API must expose the
registry default for non-secrets without ever serialising a secret value.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from mcp_gateway.api.config import _entry_out
from mcp_gateway.api.schemas.config import ConfigEntryOut
from mcp_gateway.config import validate_config_snapshot
from mcp_gateway.config_registry import (
    CONFIG_SPECS,
    SECRET_KEYS,
    SECTION_ORDER,
    SECTION_UI_GROUPS,
    UiGroupSpec,
)

_OAUTH2_BASELINE: dict[str, Any] = {
    "agent_auth_mode": "oauth2",
    "oidc_issuer_url": "https://issuer.example",
    "oidc_client_id": "gateway",
    "oidc_redirect_uri": "http://localhost:8000/api/auth/oidc/callback",
    "oidc_agent_redirect_uri": "http://127.0.0.1:19876/callback",
}


class _Store:
    def pending_restart(self, key: str) -> bool:  # noqa: ARG002 - protocol stub
        return False


class _Row:
    revision = 3
    updated_at = datetime(2026, 1, 1, tzinfo=UTC)
    updated_by = "admin"


def _assignments() -> list[tuple[str, UiGroupSpec]]:
    return [(section, group) for section, groups in SECTION_UI_GROUPS.items() for group in groups]


def _advanced_keys() -> set[str]:
    return {key for _, group in _assignments() if group.advanced for key in group.keys}


def _mode_required_keys() -> set[str]:
    """Keys the canonical validator requires while a mode is active.

    Derived from behaviour, not a hand-maintained list: a complete oauth2
    snapshot is valid, and removing each key must make it invalid.
    """
    validate_config_snapshot(_OAUTH2_BASELINE)
    required: set[str] = set()
    for key in _OAUTH2_BASELINE:
        if key == "agent_auth_mode":
            continue
        candidate = {k: v for k, v in _OAUTH2_BASELINE.items() if k != key}
        with pytest.raises(ValueError):
            validate_config_snapshot(candidate)
        required.add(key)
    return required


def test_every_visible_key_belongs_to_exactly_one_declared_group() -> None:
    seen: dict[str, str] = {}
    for section, group in _assignments():
        assert group.id and group.label
        for key in group.keys:
            assert key not in seen, f"{key} appears in {seen[key]} and {group.id}"
            seen[key] = group.id
            spec = CONFIG_SPECS[key]
            assert spec.section == section
            assert spec.ui_group == group.id
            assert spec.ui_group_label == group.label
            assert spec.advanced is group.advanced

    visible = {key for key, spec in CONFIG_SPECS.items() if not spec.ui_hidden}
    assert set(seen) == visible
    for key in visible:
        spec = CONFIG_SPECS[key]
        assert spec.ui_group is not None
        assert spec.ui_group_label


def test_group_order_is_dense_and_unique_per_section() -> None:
    for section, groups in SECTION_UI_GROUPS.items():
        assert groups, section
        ids = [group.id for group in groups]
        assert len(ids) == len(set(ids)), section
        for group in groups:
            spec = CONFIG_SPECS[group.keys[0]]
            assert spec.ui_group_order == groups.index(group)
            assert all(
                CONFIG_SPECS[key].ui_group_order == spec.ui_group_order for key in group.keys
            )


def test_declared_sections_match_the_visible_sections() -> None:
    visible_sections = {spec.section for spec in CONFIG_SPECS.values() if not spec.ui_hidden}
    assert set(SECTION_UI_GROUPS) == visible_sections
    assert set(SECTION_UI_GROUPS) <= set(SECTION_ORDER)


def test_advanced_groups_never_hold_mode_required_keys() -> None:
    required = _mode_required_keys()
    # Guard the derivation: these are the oauth2 fields the UI must never hide.
    assert {"oidc_issuer_url", "oidc_client_id", "oidc_redirect_uri"} <= required
    assert _advanced_keys().isdisjoint(required)


def test_secret_keys_stay_secret_and_grouped() -> None:
    for key in SECRET_KEYS:
        spec = CONFIG_SPECS[key]
        assert spec.secret is True
        assert spec.ui_group is not None
        assert spec.default == ""


def test_entry_out_exposes_group_default_and_no_secret_value() -> None:
    store = _Store()
    row = _Row()

    plain = _entry_out(store, CONFIG_SPECS["db_retry_max_attempts"], row, value=5)
    assert plain.ui_group == "retry"
    assert plain.ui_group_label == "Retry policy"
    assert plain.advanced is False
    assert plain.default == 3

    secret_spec = CONFIG_SPECS["csrf_secret"]
    secret = _entry_out(store, secret_spec, None, hint=None)
    assert secret.secret is True
    assert secret.value is None
    assert secret.default is None
    assert secret.configured is False
    dumped = secret.model_dump()
    assert "value" in dumped and dumped["value"] is None
    assert "csrf" not in str(dumped.get("hint") or "")


def test_config_entry_schema_documents_optional_group_fields() -> None:
    fields = ConfigEntryOut.model_fields
    assert fields["ui_group"].default is None
    assert fields["ui_group_label"].default is None
    assert fields["ui_group_order"].default == 0
    assert fields["advanced"].default is False
    assert fields["default"].default is None
