"""Static coverage for draft secret saves through the config API/store.

The Settings form now keeps secret keep/replace/clear in the same draft as
ordinary fields and commits them with one save. These tests drive the route and
the store's validation without a database; the DB-backed atomicity case lives in
tests/e2e/test_config_core.py.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from mcp_gateway.api import config as config_api
from mcp_gateway.api.config import update_config
from mcp_gateway.api.schemas.config import ConfigUpdateIn
from mcp_gateway.config_store import ConfigError, ConfigStore


class _Store:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def update(
        self,
        changes: dict[str, object],
        *,
        secret_changes: dict[str, str | None],
        expected_revision: int,
        actor: str,
    ) -> int:
        self.calls.append(
            {
                "changes": changes,
                "secret_changes": secret_changes,
                "expected_revision": expected_revision,
                "actor": actor,
            }
        )
        return 12


class _Snapshot:
    def get(self, key: str, default: object = None) -> object:
        return default


def _request() -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(admin_user_id="admin-1"))


async def _call(
    monkeypatch: pytest.MonkeyPatch,
    body: ConfigUpdateIn,
    store: _Store,
    audits: list[tuple[str, dict[str, object]]],
) -> object:
    async def fake_audit(operation: str, **fields: object) -> None:
        audits.append((operation, fields))

    monkeypatch.setattr(config_api, "_audit", fake_audit)
    return await update_config(body, _request(), store=store, snapshot=_Snapshot())


def test_config_update_schema_defaults_to_no_changes() -> None:
    body = ConfigUpdateIn(expected_revision=3)
    assert body.changes == {}
    assert body.secrets == {}


async def test_draft_secret_set_and_clear_save_in_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    audits: list[tuple[str, dict[str, object]]] = []
    body = ConfigUpdateIn(
        changes={"rbac_cache_ttl": 45},
        secrets={"oidc_client_secret": "new-value", "webhook_secret": None},
        expected_revision=7,
    )

    result = await _call(monkeypatch, body, store, audits)

    assert store.calls == [
        {
            "changes": {"rbac_cache_ttl": 45},
            "secret_changes": {"oidc_client_secret": "new-value", "webhook_secret": None},
            "expected_revision": 7,
            "actor": "admin-1",
        }
    ]
    assert result.revision == 12
    assert set(result.applied) == {"rbac_cache_ttl", "oidc_client_secret", "webhook_secret"}
    secret_audits = [fields for operation, fields in audits if operation == "config_secret_rotated"]
    assert {(item["setting_key"], item["configured"]) for item in secret_audits} == {
        ("oidc_client_secret", True),
        ("webhook_secret", False),
    }
    # Values are never copied into audit details.
    assert "new-value" not in repr(audits)


async def test_empty_secret_value_is_rejected_without_calling_the_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    body = ConfigUpdateIn(secrets={"oidc_client_secret": ""}, expected_revision=7)

    with pytest.raises(HTTPException) as excinfo:
        await _call(monkeypatch, body, store, [])

    assert excinfo.value.status_code == 400
    assert "oidc_client_secret" in excinfo.value.detail
    assert "null" in excinfo.value.detail
    assert store.calls == []


async def test_secret_map_rejects_unknown_and_non_secret_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    for key, status in (("not_a_key", 404), ("rbac_cache_ttl", 400)):
        body = ConfigUpdateIn(secrets={key: "value"}, expected_revision=7)
        with pytest.raises(HTTPException) as excinfo:
            await _call(monkeypatch, body, store, [])
        assert excinfo.value.status_code == status
        assert key in excinfo.value.detail
    assert store.calls == []


async def test_changes_map_still_rejects_secret_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    body = ConfigUpdateIn(changes={"oidc_client_secret": "value"}, expected_revision=7)

    with pytest.raises(HTTPException) as excinfo:
        await _call(monkeypatch, body, store, [])

    assert excinfo.value.status_code == 400
    assert "secrets map" in excinfo.value.detail
    assert store.calls == []


async def test_store_validates_draft_secret_changes_before_touching_the_database() -> None:
    store = ConfigStore(b"k" * 32)

    with pytest.raises(ConfigError, match="no changes supplied"):
        await store.update({}, expected_revision=1, actor="admin")
    with pytest.raises(ConfigError, match="not a secret"):
        await store.update(
            {},
            secret_changes={"rbac_cache_ttl": "value"},
            expected_revision=1,
            actor="admin",
        )
    with pytest.raises(ConfigError, match="unknown config key"):
        await store.update(
            {},
            secret_changes={"not_a_key": "value"},
            expected_revision=1,
            actor="admin",
        )
    with pytest.raises(ConfigError, match="cannot be empty"):
        await store.update(
            {},
            secret_changes={"oidc_client_secret": ""},
            expected_revision=1,
            actor="admin",
        )
    with pytest.raises(ConfigError, match="use secret_changes"):
        await store.update(
            {"oidc_client_secret": "value"},
            expected_revision=1,
            actor="admin",
        )
