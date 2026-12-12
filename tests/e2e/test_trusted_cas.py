"""Trusted CA API tests (settings router + container bundle refresh)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mcp_gateway.config import settings
from mcp_gateway.mcps.ca_bundle import oidc_ssl_verify

from .conftest import bootstrap_and_login

PEM = "-----BEGIN CERTIFICATE-----\nZmFrZQ==\n-----END CERTIFICATE-----"


def test_api_list_trusted_cas_is_not_shadowed_by_settings_key(
    client: TestClient,
) -> None:
    """GET /settings/trusted-cas must hit the trusted-CA router, not settings' /{key}."""
    bootstrap_and_login(client)

    resp = client.get("/api/admin/settings/trusted-cas")
    assert resp.status_code == 200, resp.text
    assert resp.json() == []

    created = client.post(
        "/api/admin/settings/trusted-cas",
        json={"name": "corp-root", "content": PEM},
    )
    assert created.status_code == 201, created.text

    resp = client.get("/api/admin/settings/trusted-cas")
    assert resp.status_code == 200, resp.text
    assert [row["name"] for row in resp.json()] == ["corp-root"]


def test_api_create_and_delete_refresh_container_bundle(
    client: TestClient, app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle_path = tmp_path / "ca-bundle.pem"
    monkeypatch.setattr(settings, "ca_bundle_path", str(bundle_path))
    bootstrap_and_login(client)
    manager = app.state.manager

    resp = client.post(
        "/api/admin/settings/trusted-cas",
        json={"name": "corp-root", "content": PEM},
    )
    assert resp.status_code == 201, resp.text
    assert bundle_path.is_file()
    assert PEM in bundle_path.read_text(encoding="utf-8")
    assert manager.ca_bundle_path == str(bundle_path)
    assert oidc_ssl_verify() == str(bundle_path)

    ca_id = resp.json()["id"]
    resp = client.delete(f"/api/admin/settings/trusted-cas/{ca_id}")
    assert resp.status_code == 204
    # Last CA removed -> nothing injected into future launches or OIDC calls.
    assert manager.ca_bundle_path is None
    assert oidc_ssl_verify() == settings.oidc_ssl_verify


def test_api_rejects_non_pem_content(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.post(
        "/api/admin/settings/trusted-cas",
        json={"name": "junk", "content": "not a certificate"},
    )
    assert resp.status_code == 400
