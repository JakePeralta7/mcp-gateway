"""Trusted CA unit tests (bundle + trust env vars); no DB/Docker needed."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

import app.mcps.ca_bundle as ca_bundle
import app.security.tls as tls
from app.config import settings
from app.db.models import Mcp, TrustedCA
from app.mcps.ca_bundle import (
    CONTAINER_CA_DIR,
    CONTAINER_CA_PATH,
    ca_env_vars,
    default_bundle_path,
    write_ca_bundle,
)
from app.mcps.manager import McpManager
from app.mcps.runtime import DockerContainerRuntime, env_file_paths
from app.security.tls import oidc_ssl_verify, set_gateway_ca_bundle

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


@pytest.mark.parametrize("missing_file", [False, True])
def test_launch_config_without_bundle_is_noop(tmp_path: Path, missing_file: bool) -> None:
    manager = McpManager(runtime=DockerContainerRuntime())
    if missing_file:
        manager.set_ca_bundle_path(str(tmp_path / "does-not-exist.pem"))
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


def test_launch_config_falls_back_to_default_bundle_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager whose set_ca_bundle_path was never called (boot-launch race
    on secondary manager instances) still injects trust in volume mode via
    the settings-derived default bundle path when the file exists."""
    bundle = tmp_path / "ca-bundle.pem"
    bundle.write_text(PEM)
    monkeypatch.setattr(settings, "ca_bundle_volume", "mcp-gateway-ca")
    monkeypatch.setattr(settings, "ca_bundle_path", None)
    monkeypatch.setattr("app.mcps.manager.default_bundle_path", lambda: bundle)
    manager = McpManager(runtime=DockerContainerRuntime())
    assert manager.ca_bundle_path is None

    cfg = manager._launch_config(_mcp())

    assert cfg.mounts == []
    assert [(v.name, v.container, v.ro) for v in cfg.volumes] == [
        ("mcp-gateway-ca", CONTAINER_CA_DIR, True)
    ]
    for key, value in ca_env_vars().items():
        assert cfg.env[key] == value


def test_default_bundle_path_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.mark.parametrize("use_custom_ca", [True, False])
def test_write_ca_bundle_combines_public_roots_and_custom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_custom_ca: bool
) -> None:
    if not use_custom_ca:
        assert write_ca_bundle([]) is None
        return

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


def test_write_ca_bundle_replaces_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The bundle lives on a shared volume read by MCP containers at launch:
    # readers must only ever see the old complete bundle or the new complete
    # one (temp file in the same dir + os.replace), never a partial write.
    bundle_path = tmp_path / "ca-bundle.pem"
    bundle_path.write_text("previous-bundle\n", encoding="utf-8")
    monkeypatch.setattr(settings, "ca_bundle_path", str(bundle_path))

    result = write_ca_bundle([TrustedCA(name="corp", content=PEM, fingerprint="x")])

    assert result == str(bundle_path)
    content = bundle_path.read_text(encoding="utf-8")
    assert "previous-bundle" not in content
    assert PEM in content and content.endswith("\n")
    # No temp files are left behind in the bundle directory.
    assert [p.name for p in tmp_path.iterdir()] == ["ca-bundle.pem"]


def test_oidc_ssl_verify_uses_gateway_ca_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    """OIDC HTTP calls must trust the same CAs as JWKS validation."""
    # The mcps.ca_bundle names are a one-release shim for the same objects.
    assert ca_bundle.oidc_ssl_verify is oidc_ssl_verify
    assert ca_bundle.set_gateway_ca_bundle is set_gateway_ca_bundle
    # Restore the module global after the test so it cannot leak into others.
    monkeypatch.setattr(tls, "_gateway_ca_bundle", None)
    set_gateway_ca_bundle("/tmp/gateway-ca.pem")
    assert oidc_ssl_verify(True) == "/tmp/gateway-ca.pem"
    set_gateway_ca_bundle(None)
    assert oidc_ssl_verify(True) is True
    assert oidc_ssl_verify(False) is False


def test_resolve_oidc_ssl_verify_defers_none_to_bundle_or_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tls, "_gateway_ca_bundle", None)
    assert tls.resolve_oidc_ssl_verify(None, False) is False
    assert tls.resolve_oidc_ssl_verify(None, True) is True
    assert tls.resolve_oidc_ssl_verify("/custom-ca.pem", True) == "/custom-ca.pem"
    assert tls.resolve_oidc_ssl_verify(False, True) is False

    monkeypatch.setattr(tls, "_gateway_ca_bundle", "/bundle.pem")
    assert tls.resolve_oidc_ssl_verify(None, True) == "/bundle.pem"
    assert tls.resolve_oidc_ssl_verify("/custom-ca.pem", True) == "/custom-ca.pem"
