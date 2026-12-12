"""E2E: secret env vars are flagged, redacted, preserved, and clearable."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from mcp_gateway.api.services import mcp_cfg
from mcp_gateway.mcps.catalog import _load_entry_file, list_catalog
from mcp_gateway.mcps.env_secrets import (
    decrypt_env_from_storage,
    encrypt_env_for_storage,
    is_encrypted_env_value,
)
from mcp_gateway.secrets import SecretsError
from tests.e2e.conftest import bootstrap_and_login, create_workspace

# A credential-looking name must be flagged. Kept deliberately blunt so a new
# catalog entry shipping an unmasked token fails the suite.
CREDENTIAL_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|API_KEY|ACCESS_KEY|KEY_ID|CREDENTIAL", re.I)

EXPECTED_SECRETS = {
    ("clickhouse", "CLICKHOUSE_PASSWORD"),
    ("forgejo", "FORGEJO_ACCESS_TOKEN"),
    ("github", "GITHUB_PERSONAL_ACCESS_TOKEN"),
    ("huggingface", "HF_TOKEN"),
    ("poznote", "POZNOTE_MCP_AUTH_TOKEN"),
    ("s3", "AWS_ACCESS_KEY_ID"),
    ("s3", "AWS_SECRET_ACCESS_KEY"),
    ("searxng", "SEARXNG_API_TOKEN"),
    ("truenas", "TRUENAS_API_KEY"),
}


def _stored_env(mcp_id: int) -> dict[str, Any]:
    """Read the env straight from the DB, bypassing the redacting response."""
    from mcp_gateway.db.models import Mcp
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _fetch() -> dict[str, Any]:
        async with session_factory() as db:
            row = await db.get(Mcp, mcp_id)
            assert row is not None, f"mcp {mcp_id} not found"
            return dict(row.env or {})

    return asyncio.run(_fetch())


def _decrypted_env(mcp_id: int) -> dict[str, str]:
    """The env a launch would see: stored values after transparent decrypt."""
    return decrypt_env_from_storage(_stored_env(mcp_id))


def _launch_env(mcp_id: int) -> dict[str, str]:
    """Env from the resolved launch config (``mcp_cfg``) for a stored row."""
    from mcp_gateway.db.models import Mcp
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _fetch() -> dict[str, str]:
        async with session_factory() as db:
            row = await db.get(Mcp, mcp_id)
            assert row is not None, f"mcp {mcp_id} not found"
            return dict(mcp_cfg(row).env)

    return asyncio.run(_fetch())


def _stored_snapshot(mcp_id: int) -> dict[str, Any]:
    """Read container_json straight from the DB."""
    from mcp_gateway.db.models import Mcp
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _fetch() -> dict[str, Any]:
        async with session_factory() as db:
            row = await db.get(Mcp, mcp_id)
            assert row is not None, f"mcp {mcp_id} not found"
            return dict(row.container_json or {})

    return asyncio.run(_fetch())


def _rewrite_stored_env(mcp_id: int, env: dict[str, Any]) -> None:
    """Overwrite mcps.env directly, simulating a pre-encryption legacy row."""
    from mcp_gateway.db.models import Mcp
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _write() -> None:
        async with session_factory() as db:
            row = await db.get(Mcp, mcp_id)
            assert row is not None, f"mcp {mcp_id} not found"
            row.env = env
            await db.commit()

    asyncio.run(_write())


def _create_secret_mcp(client: TestClient, name: str, ws_id: int) -> dict:
    resp = client.post(
        "/api/admin/mcps",
        json={
            "name": name,
            "catalog_key": "forgejo",
            "workspace_id": ws_id,
            # Never launch a container: these tests only inspect the API + DB.
            "enabled": False,
            "env": {
                "FORGEJO_URL": "https://cf.example",
                "FORGEJO_ACCESS_TOKEN": "super-secret-token",
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# -- catalog ---------------------------------------------------------------


def test_expected_secrets_are_flagged() -> None:
    flagged = {
        (entry.key, v.name)
        for entry in list_catalog()
        for v in entry.env
        if v.secret
    }
    assert flagged == EXPECTED_SECRETS


def test_credential_names_are_all_flagged() -> None:
    """The regex never disagrees with what the YAML actually tagged."""
    unflagged = [
        (entry.key, v.name)
        for entry in list_catalog()
        for v in entry.env
        if not v.secret
    ]
    for key, name in unflagged:
        assert not CREDENTIAL_NAME.search(name), (
            f"{key}: {name} looks like a credential but is not marked secret"
        )


def test_secret_with_default_is_rejected(tmp_path) -> None:
    """A secret default would be committed to git alongside the catalog."""
    entry_file = tmp_path / "badsecret.yaml"
    entry_file.write_text(
        "key: badsecret\n"
        "name: Bad Secret\n"
        "image: example/bad\n"
        "env:\n"
        "  - name: API_KEY\n"
        "    secret: true\n"
        "    default: hunter2\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="secret but declares a default"):
        _load_entry_file(entry_file)


# -- API -------------------------------------------------------------------


def test_catalog_out_marks_secret(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/admin/mcps/catalog/forgejo")
    assert resp.status_code == 200
    env = {v["name"]: v for v in resp.json()["env"]}
    assert env["FORGEJO_ACCESS_TOKEN"]["secret"] is True
    assert env["FORGEJO_URL"]["secret"] is False


def test_secret_value_is_never_returned(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-read")
    mcp = _create_secret_mcp(client, "sec-read-mcp", ws["id"])

    resp = client.get(f"/api/admin/mcps/{mcp['id']}")
    assert resp.status_code == 200
    data = resp.json()

    assert "super-secret-token" not in data["container"]["env"].values()
    assert "FORGEJO_ACCESS_TOKEN" not in data["container"]["env"]
    # Plaintext values stay visible so they can be proofread before saving.
    assert data["container"]["env"]["FORGEJO_URL"] == "https://cf.example"
    assert data["redacted_env"] == ["FORGEJO_ACCESS_TOKEN"]


def test_secret_survives_an_update_that_omits_it(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-keep")
    mcp = _create_secret_mcp(client, "sec-keep-mcp", ws["id"])

    resp = client.put(
        f"/api/admin/mcps/{mcp['id']}",
        json={
            "name": "sec-keep-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "env": {"FORGEJO_URL": "https://cf.example"},
            # FORGEJO_ACCESS_TOKEN deliberately absent: it is not in the form.
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["redacted_env"] == ["FORGEJO_ACCESS_TOKEN"]
    assert _decrypted_env(mcp["id"])["FORGEJO_ACCESS_TOKEN"] == "super-secret-token"


def test_update_can_replace_a_secret_value(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-replace")
    mcp = _create_secret_mcp(client, "sec-replace-mcp", ws["id"])

    resp = client.put(
        f"/api/admin/mcps/{mcp['id']}",
        json={
            "name": "sec-replace-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "env": {"FORGEJO_ACCESS_TOKEN": "rotated-token"},
        },
    )
    assert resp.status_code == 200, resp.text
    assert _decrypted_env(mcp["id"])["FORGEJO_ACCESS_TOKEN"] == "rotated-token"
    # Still redacted even after being rewritten.
    assert "rotated-token" not in resp.text


def test_clear_secrets_drops_the_value(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-clear")
    mcp = _create_secret_mcp(client, "sec-clear-mcp", ws["id"])

    resp = client.put(
        f"/api/admin/mcps/{mcp['id']}",
        json={
            "name": "sec-clear-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "env": {"FORGEJO_URL": "https://cf.example"},
            "clear_secrets": ["FORGEJO_ACCESS_TOKEN"],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["redacted_env"] == []
    assert "FORGEJO_ACCESS_TOKEN" not in _stored_env(mcp["id"])


def test_clear_secrets_rejects_a_plain_env_var(client: TestClient) -> None:
    """A value the client can already read must not be clearable this way."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-400")
    mcp = _create_secret_mcp(client, "sec-400-mcp", ws["id"])

    resp = client.put(
        f"/api/admin/mcps/{mcp['id']}",
        json={
            "name": "sec-400-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "clear_secrets": ["FORGEJO_URL"],
        },
    )
    assert resp.status_code == 400, resp.text
    assert "FORGEJO_URL" in resp.json()["detail"]
    # The rejection happened before anything was written.
    assert _stored_env(mcp["id"])["FORGEJO_URL"] == "https://cf.example"


def test_create_rejects_clear_secrets(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-create-400")
    resp = client.post(
        "/api/admin/mcps",
        json={
            "name": "sec-create-400-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "clear_secrets": ["FORGEJO_ACCESS_TOKEN"],
        },
    )
    assert resp.status_code == 400, resp.text


# -- encryption at rest ------------------------------------------------------


def test_secret_value_is_encrypted_at_rest(client: TestClient) -> None:
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-rest")
    mcp = _create_secret_mcp(client, "sec-rest-mcp", ws["id"])

    stored = _stored_env(mcp["id"])
    # No plaintext at rest, and the stored shape is the self-describing
    # envelope wrapper. Non-secret values stay plaintext by design.
    assert "super-secret-token" not in json.dumps(stored)
    assert is_encrypted_env_value(stored["FORGEJO_ACCESS_TOKEN"])
    assert stored["FORGEJO_URL"] == "https://cf.example"
    # The launch config decrypts transparently back to the original value.
    assert _launch_env(mcp["id"])["FORGEJO_ACCESS_TOKEN"] == "super-secret-token"
    assert _launch_env(mcp["id"])["FORGEJO_URL"] == "https://cf.example"


def test_snapshot_strips_all_env_values(client: TestClient) -> None:
    """container_json masks declared secrets AND undeclared/plaintext keys."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-snap")
    resp = client.post(
        "/api/admin/mcps",
        json={
            "name": "sec-snap-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "env": {
                "FORGEJO_URL": "https://cf.example",
                "FORGEJO_ACCESS_TOKEN": "super-secret-token",
                "UNDECLARED_KEY": "undeclared-value-xyz",
            },
        },
    )
    assert resp.status_code == 201, resp.text
    mcp_id = resp.json()["id"]

    snapshot = _stored_snapshot(mcp_id)
    blob = json.dumps(snapshot)
    for plaintext in ("super-secret-token", "https://cf.example", "undeclared-value-xyz"):
        assert plaintext not in blob
    # Keys are kept, every value masked.
    assert snapshot["env"]["FORGEJO_ACCESS_TOKEN"] == ""
    assert snapshot["env"]["FORGEJO_URL"] == ""
    assert snapshot["env"]["UNDECLARED_KEY"] == ""
    assert set(snapshot["env"].values()) == {""}
    # ...while the launch config still resolves the real user values.
    launch = _launch_env(mcp_id)
    assert launch["FORGEJO_ACCESS_TOKEN"] == "super-secret-token"
    assert launch["UNDECLARED_KEY"] == "undeclared-value-xyz"


def test_legacy_plaintext_env_row_still_reads(client: TestClient) -> None:
    """Pre-encryption rows (plaintext strings) decrypt-or-passthrough."""
    bootstrap_and_login(client)
    ws = create_workspace(client, "sec-legacy")
    mcp = _create_secret_mcp(client, "sec-legacy-mcp", ws["id"])
    _rewrite_stored_env(
        mcp["id"],
        {
            "FORGEJO_URL": "https://legacy.example",
            "FORGEJO_ACCESS_TOKEN": "legacy-plain-token",
        },
    )

    # Launch config resolution yields the legacy plaintext values.
    launch = _launch_env(mcp["id"])
    assert launch["FORGEJO_ACCESS_TOKEN"] == "legacy-plain-token"
    assert launch["FORGEJO_URL"] == "https://legacy.example"

    # The API still redacts the (now legacy) secret value.
    resp = client.get(f"/api/admin/mcps/{mcp['id']}")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["redacted_env"] == ["FORGEJO_ACCESS_TOKEN"]
    assert "legacy-plain-token" not in resp.text
    assert data["container"]["env"]["FORGEJO_URL"] == "https://legacy.example"

    # A subsequent save lazily re-encrypts the legacy secret at rest.
    resp = client.put(
        f"/api/admin/mcps/{mcp['id']}",
        json={
            "name": "sec-legacy-mcp",
            "catalog_key": "forgejo",
            "workspace_id": ws["id"],
            "enabled": False,
            "env": {"FORGEJO_URL": "https://legacy.example"},
        },
    )
    assert resp.status_code == 200, resp.text
    stored = _stored_env(mcp["id"])
    assert "legacy-plain-token" not in json.dumps(stored)
    assert is_encrypted_env_value(stored["FORGEJO_ACCESS_TOKEN"])
    assert _decrypted_env(mcp["id"])["FORGEJO_ACCESS_TOKEN"] == "legacy-plain-token"


# -- malformed wrappers fail closed -------------------------------------------

# Near-shape dicts that miss is_encrypted_env_value: extra keys, non-string
# ciphertext, empty dict, wrong marker. Unreachable via the API (input is
# validated dict[str, str]); only a direct DB write can plant these.
MALFORMED_WRAPPERS = [
    {"__enc": "x", "extra": 1},
    {"__enc": 123},
    {},
    {"other": 1},
]


@pytest.mark.parametrize("value", MALFORMED_WRAPPERS)
def test_malformed_env_wrapper_fails_closed_on_decrypt(value: Any) -> None:
    with pytest.raises(SecretsError, match="malformed encrypted env value"):
        decrypt_env_from_storage({"SOME_KEY": value})


@pytest.mark.parametrize("value", MALFORMED_WRAPPERS)
def test_malformed_env_wrapper_fails_closed_on_encrypt(value: Any) -> None:
    with pytest.raises(SecretsError, match="malformed encrypted env value"):
        encrypt_env_for_storage({"SOME_KEY": value}, frozenset())


def test_exact_wrapper_and_legacy_plaintext_still_pass() -> None:
    # Legacy plaintext strings pass through both paths untouched.
    assert decrypt_env_from_storage({"PLAIN": "value"}) == {"PLAIN": "value"}
    assert encrypt_env_for_storage({"PLAIN": "value"}, frozenset()) == {"PLAIN": "value"}
    # An exact-shape wrapper is a legitimate stored value: the write path
    # preserves it byte-for-byte (preserve-on-omit), without needing a key.
    wrapper = {"__enc": "opaque-ciphertext"}
    assert encrypt_env_for_storage({"SECRET": wrapper}, frozenset({"SECRET"})) == {
        "SECRET": wrapper
    }
