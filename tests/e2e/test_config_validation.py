"""Fast checks for fail-fast configuration validation (no DB/Docker needed)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mcp_gateway.config import Settings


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


def test_unknown_gateway_variable_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # extra="forbid" applies to model fields, not env vars.
    # Unknown GATEWAY_* env vars are silently ignored by pydantic-settings.
    monkeypatch.setenv("GATEWAY_NOT_A_REAL_SETTING", "x")
    settings = Settings(_env_file=None)
    assert not hasattr(settings, "not_a_real_setting")
