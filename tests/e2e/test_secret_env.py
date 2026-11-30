"""E2E: secret env vars are flagged, redacted, preserved, and clearable."""

from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from mcp_gateway.mcps.catalog import _load_entry_file, list_catalog
from tests.e2e.conftest import bootstrap_and_login, create_workspace

# A credential-looking name must be flagged. Kept deliberately blunt so a new
# catalog entry shipping an unmasked token fails the suite.
CREDENTIAL_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|API_KEY|ACCESS_KEY|KEY_ID|CREDENTIAL", re.I)

EXPECTED_SECRETS = {
    ("clickhouse", "CLICKHOUSE_PASSWORD"),
    ("forgejo", "FORGEJO_ACCESS_TOKEN"),
    ("github", "GITHUB_PERSONAL_ACCESS_TOKEN"),
    ("poznote", "POZNOTE_MCP_AUTH_TOKEN"),
    ("s3", "AWS_ACCESS_KEY_ID"),
    ("s3", "AWS_SECRET_ACCESS_KEY"),
    ("truenas", "TRUENAS_API_KEY"),
}


def _stored_env(mcp_id: int) -> dict[str, str]:
    """Read the env straight from the DB, bypassing the redacting response."""
    from mcp_gateway.db.models import Mcp
    from mcp_gateway.db.session import session_factory

    assert session_factory is not None

    async def _fetch() -> dict[str, str]:
        async with session_factory() as db:
            row = await db.get(Mcp, mcp_id)
            assert row is not None, f"mcp {mcp_id} not found"
            return dict(row.env or {})

    return asyncio.run(_fetch())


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
    for key, name in EXPECTED_SECRETS:
        assert CREDENTIAL_NAME.search(name), f"{key}: {name} should look like a credential"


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
    assert _stored_env(mcp["id"])["FORGEJO_ACCESS_TOKEN"] == "super-secret-token"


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
    assert _stored_env(mcp["id"])["FORGEJO_ACCESS_TOKEN"] == "rotated-token"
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
