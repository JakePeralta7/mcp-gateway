"""Trusted CA injection into MCP containers (bundle + trust env vars)."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mcp_gateway.config import settings
from mcp_gateway.db.models import Mcp, TrustedCA
from mcp_gateway.mcps.ca_bundle import (
    CONTAINER_CA_DIR,
    CONTAINER_CA_PATH,
    ca_env_vars,
    default_bundle_path,
    oidc_ssl_verify,
    set_gateway_ca_bundle,
    write_ca_bundle,
)
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import DockerContainerRuntime, env_file_paths

from .conftest import bootstrap_and_login

PEM = "-----BEGIN CERTIFICATE-----\nZmFrZQ==\n-----END CERTIFICATE-----"


def _mcp(env: dict[str, str] | None = None) -> Mcp:
    container_json: dict = {"image": "test:latest"}
    if env:
        container_json["env"] = env
    return Mcp(
        name="ca-mcp",
        transport="stdio",
        catalog_key="",  # falsy -> fall back to container_json
        container_json=container_json,
        persistent=False,
    )


def test_ca_env_vars_point_at_container_path() -> None:
    envs = ca_env_vars()
    assert set(envs) == {
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
    }
    assert set(envs.values()) == {CONTAINER_CA_PATH}


def test_launch_config_without_bundle_is_noop() -> None:
    manager = McpManager(runtime=DockerContainerRuntime())
    cfg = manager._launch_config(_mcp())
    assert cfg.mounts == []
    assert CONTAINER_CA_PATH not in cfg.env.values()


def test_launch_config_injects_mount_and_trust_env(tmp_path: Path) -> None:
    bundle = tmp_path / "ca-bundle.pem"
    bundle.write_text(PEM)
    manager = McpManager(runtime=DockerContainerRuntime())
    manager.set_ca_bundle_path(str(bundle))

    cfg = manager._launch_config(_mcp())

    assert [(m.host, m.container, m.ro) for m in cfg.mounts] == [
        (str(bundle), CONTAINER_CA_PATH, True)
    ]
    for key, value in ca_env_vars().items():
        assert cfg.env[key] == value

    runtime = DockerContainerRuntime()
    argv = runtime.run_argv(cfg, "test-container")
    expected_mount = f"type=bind,source={bundle},target={CONTAINER_CA_PATH},readonly"
    mount_opts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert expected_mount in mount_opts

    # Env is passed through a private env file, never as argv: the docker
    # command line is world-readable in the process table.
    env_files = [argv[i + 1] for i, a in enumerate(argv) if a == "--env-file"]
    assert len(env_files) == 1
    env_file = Path(env_files[0])
    try:
        env_text = env_file.read_text(encoding="utf-8")
    finally:
        asyncio.run(runtime.cleanup_env_files(env_file_paths(argv)))
    for key, value in ca_env_vars().items():
        assert f"{key}={value}" in env_text.splitlines()
        assert value not in argv


def test_launch_config_missing_bundle_file_is_noop(tmp_path: Path) -> None:
    manager = McpManager(runtime=DockerContainerRuntime())
    manager.set_ca_bundle_path(str(tmp_path / "does-not-exist.pem"))
    cfg = manager._launch_config(_mcp())
    assert cfg.mounts == []


def test_volume_mode_injects_named_volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gateway-in-container deployments share the bundle via a named volume."""
    bundle = tmp_path / "ca-bundle.pem"
    bundle.write_text(PEM)
    monkeypatch.setattr(settings, "ca_bundle_volume", "mcp-gateway-ca")
    manager = McpManager(runtime=DockerContainerRuntime())
    manager.set_ca_bundle_path(str(bundle))

    cfg = manager._launch_config(_mcp())

    assert cfg.mounts == []
    assert [(v.name, v.container, v.ro) for v in cfg.volumes] == [
        ("mcp-gateway-ca", CONTAINER_CA_DIR, True)
    ]
    for key, value in ca_env_vars().items():
        assert cfg.env[key] == value

    argv = DockerContainerRuntime().run_argv(cfg, "test-container")
    mount_opts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert f"type=volume,source=mcp-gateway-ca,target={CONTAINER_CA_DIR},readonly" in mount_opts


def test_default_bundle_path_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ca_bundle_volume", None)
    monkeypatch.setattr(settings, "ca_bundle_path", None)
    assert default_bundle_path() == Path(tempfile.gettempdir()) / "mcp-gateway-mcp-ca-bundle.pem"

    monkeypatch.setattr(settings, "ca_bundle_path", str(tmp_path / "explicit.pem"))
    assert default_bundle_path() == tmp_path / "explicit.pem"

    # Volume mode wins over the explicit path (containerized deployment).
    monkeypatch.setattr(settings, "ca_bundle_volume", "mcp-gateway-ca")
    assert default_bundle_path() == Path(CONTAINER_CA_DIR) / "ca-bundle.pem"


def test_explicit_env_wins_over_injected_trust_vars(tmp_path: Path) -> None:
    bundle = tmp_path / "ca-bundle.pem"
    bundle.write_text(PEM)
    manager = McpManager(runtime=DockerContainerRuntime())
    manager.set_ca_bundle_path(str(bundle))

    cfg = manager._launch_config(_mcp(env={"SSL_CERT_FILE": "/custom/store.pem"}))

    assert cfg.env["SSL_CERT_FILE"] == "/custom/store.pem"
    # The other trust vars are still injected.
    assert cfg.env["NODE_EXTRA_CA_CERTS"] == CONTAINER_CA_PATH


def test_write_ca_bundle_combines_public_roots_and_custom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle_path = tmp_path / "nested" / "ca-bundle.pem"
    monkeypatch.setattr(settings, "ca_bundle_path", str(bundle_path))

    result = write_ca_bundle([TrustedCA(name="corp", content=PEM, fingerprint="x")])

    assert result == str(bundle_path)
    content = bundle_path.read_text(encoding="utf-8")
    assert PEM in content
    try:
        import certifi

        # Public roots are included so replacing trust stores stays safe.
        assert len(content) > len(PEM)
        assert Path(certifi.where()).read_text(encoding="utf-8")[:100] in content
    except ImportError:  # pragma: no cover - certifi ships with httpx
        pass


def test_write_ca_bundle_without_cas_returns_none() -> None:
    assert write_ca_bundle([]) is None


def test_oidc_ssl_verify_uses_gateway_ca_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    """OIDC HTTP calls must trust the same CAs as JWKS validation."""
    monkeypatch.setattr(settings, "oidc_ssl_verify", True)
    set_gateway_ca_bundle("/tmp/gateway-ca.pem")
    assert oidc_ssl_verify() == "/tmp/gateway-ca.pem"
    set_gateway_ca_bundle(None)
    assert oidc_ssl_verify() is True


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
