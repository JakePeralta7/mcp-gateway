"""Fast checks for fail-fast configuration validation (no DB/Docker needed)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mcp_gateway.config import Settings, validate_config_snapshot
from mcp_gateway.secrets import (
    SecretsError,
    encode_master_key,
    generate_master_key,
    load_master_key,
)


def test_defaults_validate() -> None:
    settings = Settings(_env_file=None)
    assert settings.container_runtime in {"auto", "docker", "podman"}
    assert settings.otel_exporter_otlp_protocol == "grpc"


@pytest.mark.parametrize("value", ["invalid", "containerd", ""])
def test_invalid_container_runtime_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, container_runtime=value)


def test_invalid_log_level_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="verbose")


def test_oauth2_requires_issuer_and_client() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            agent_auth_mode="oauth2",
            oidc_issuer_url="",
            oidc_client_id="",
        )


def test_invalid_otel_protocol_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, otel_exporter_otlp_protocol="kafka")


def test_otel_endpoint_must_be_http() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, otel_exporter_otlp_endpoint="localhost:4317")


def test_otel_endpoint_accepts_http() -> None:
    settings = Settings(
        _env_file=None,
        otel_exporter_otlp_endpoint="http://otel-collector:4317",
        otel_exporter_otlp_protocol="http",
        environment="staging",
    )
    assert settings.otel_exporter_otlp_protocol == "http"
    assert settings.environment == "staging"


def test_tool_cache_ttl_zero_disables_cache() -> None:
    settings = Settings(_env_file=None, tool_cache_ttl_seconds=0)
    assert settings.tool_cache_ttl_seconds == 0


def test_negative_tool_cache_ttl_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, tool_cache_ttl_seconds=-1)


def test_environment_cannot_configure_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runtime config is DB-only: GATEWAY_* variables are inert."""
    monkeypatch.setenv("GATEWAY_LOG_LEVEL", "error")
    monkeypatch.setenv("GATEWAY_AGENT_AUTH_MODE", "oauth2")
    monkeypatch.setenv("GATEWAY_NOT_A_REAL_SETTING", "x")
    settings = Settings()
    assert settings.log_level == "info"
    assert settings.agent_auth_mode == "api_key"
    assert not hasattr(settings, "not_a_real_setting")


def test_private_environment_prefix_cannot_configure_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even the former private env prefix is inert; only Postgres is authoritative."""
    monkeypatch.setenv("MCP_GATEWAY_INTERNAL_LOG_LEVEL", "error")
    monkeypatch.setenv("MCP_GATEWAY_INTERNAL_AGENT_AUTH_MODE", "oauth2")
    settings = Settings()
    assert settings.log_level == "info"
    assert settings.agent_auth_mode == "api_key"


@pytest.mark.parametrize(
    "changes",
    [
        {"agent_auth_mode": "oauth2"},
        {"agent_auth_mode": "oauth2", "oidc_issuer_url": "https://issuer.example"},
        {
            "agent_auth_mode": "oauth2",
            "oidc_issuer_url": "https://issuer.example",
            "oidc_client_id": "gateway",
        },
        {
            "agent_auth_mode": "oauth2",
            "oidc_issuer_url": "https://issuer.example",
            "oidc_client_id": "gateway",
            "oidc_redirect_uri": "http://localhost:8000/api/auth/oidc/callback",
        },
    ],
)
def test_canonical_snapshot_validation_rejects_incomplete_oauth2(changes: dict) -> None:
    with pytest.raises(ValueError):
        validate_config_snapshot(changes)


def test_canonical_snapshot_validation_accepts_complete_oauth2() -> None:
    validate_config_snapshot(
        {
            "agent_auth_mode": "oauth2",
            "oidc_issuer_url": "https://issuer.example",
            "oidc_client_id": "gateway",
            "oidc_redirect_uri": "http://localhost:8000/api/auth/oidc/callback",
            "oidc_agent_redirect_uri": "http://127.0.0.1:19876/callback",
        }
    )


def test_placeholder_master_key_is_rejected(tmp_path) -> None:
    path = tmp_path / "bootstrap.toml"
    path.write_text(
        '[bootstrap]\nmaster_key = "REPLACE_WITH_GENERATED_BASE64_KEY"\n',
        encoding="utf-8",
    )
    with pytest.raises(SecretsError, match="placeholder"):
        load_master_key(path)


def test_passphrase_master_key_is_rejected(tmp_path) -> None:
    path = tmp_path / "bootstrap.toml"
    path.write_text('[bootstrap]\nmaster_key = "human-passphrase"\n', encoding="utf-8")
    with pytest.raises(SecretsError, match="base64"):
        load_master_key(path)


def test_generated_master_key_is_accepted(tmp_path) -> None:
    path = tmp_path / "bootstrap.toml"
    path.write_text(
        f'[bootstrap]\nmaster_key = "{encode_master_key(generate_master_key())}"\n',
        encoding="utf-8",
    )
    assert len(load_master_key(path)) == 32
