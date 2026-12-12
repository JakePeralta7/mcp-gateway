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


@pytest.mark.parametrize(
    ("kwargs", "valid"),
    [
        ({"otel_exporter_otlp_protocol": "kafka"}, False),
        (
            {
                "otel_exporter_otlp_endpoint": "http://otel-collector:4317",
                "otel_exporter_otlp_protocol": "http",
                "environment": "staging",
            },
            True,
        ),
    ],
)
def test_invalid_otel_protocol_rejected(kwargs: dict, valid: bool) -> None:
    if valid:
        settings = Settings(_env_file=None, **kwargs)
        assert settings.otel_exporter_otlp_protocol == "http"
        assert settings.environment == "staging"
    else:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **kwargs)


def test_otel_endpoint_must_be_http() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, otel_exporter_otlp_endpoint="localhost:4317")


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
    ("changes", "valid"),
    [
        ({"agent_auth_mode": "oauth2"}, False),
        (
            {"agent_auth_mode": "oauth2", "oidc_issuer_url": "https://issuer.example"},
            False,
        ),
        (
            {
                "agent_auth_mode": "oauth2",
                "oidc_issuer_url": "https://issuer.example",
                "oidc_client_id": "gateway",
            },
            False,
        ),
        (
            {
                "agent_auth_mode": "oauth2",
                "oidc_issuer_url": "https://issuer.example",
                "oidc_client_id": "gateway",
                "oidc_redirect_uri": "http://localhost:8000/api/auth/oidc/callback",
            },
            False,
        ),
        (
            {
                "agent_auth_mode": "oauth2",
                "oidc_issuer_url": "https://issuer.example",
                "oidc_client_id": "gateway",
                "oidc_redirect_uri": "http://localhost:8000/api/auth/oidc/callback",
                "oidc_agent_redirect_uri": "http://127.0.0.1:19876/callback",
            },
            True,
        ),
    ],
)
def test_canonical_snapshot_validation_rejects_incomplete_oauth2(
    changes: dict, valid: bool
) -> None:
    if valid:
        validate_config_snapshot(changes)
    else:
        with pytest.raises(ValueError):
            validate_config_snapshot(changes)


@pytest.mark.parametrize(
    ("changes", "valid"),
    [
        (
            {
                "public_base_url": "https://mcp.example.test",
                "session_cookie_secure": False,
            },
            False,
        ),
        # Secure defaults to false, so an https base URL alone is rejected too.
        ({"public_base_url": "https://mcp.example.test/"}, False),
        (
            {
                "public_base_url": "https://mcp.example.test",
                "session_cookie_secure": True,
            },
            True,
        ),
        # Local development over plain HTTP keeps the insecure default valid.
        (
            {
                "public_base_url": "http://localhost:8000",
                "session_cookie_secure": False,
            },
            True,
        ),
        ({"public_base_url": "", "session_cookie_secure": False}, True),
        ({"session_cookie_secure": False}, True),
    ],
)
def test_https_public_base_url_requires_secure_session_cookie(
    changes: dict, valid: bool
) -> None:
    if valid:
        validate_config_snapshot(changes)
    else:
        with pytest.raises(ValueError, match="session_cookie_secure"):
            validate_config_snapshot(changes)


@pytest.mark.parametrize(
    "database,valid",
    [
        ("gateway", True),
        ("gateway_test", True),
        ("Gateway2", True),
        ("_audit", True),
        ("gateway.test", False),
        ("gateway-test", False),
        ("1gateway", False),
        ("gateway; DROP DATABASE gateway", False),
        ("gateway users", False),
        ("", False),
    ],
)
def test_clickhouse_database_must_be_plain_identifier(database: str, valid: bool) -> None:
    if valid:
        validate_config_snapshot({"clickhouse_database": database})
    else:
        with pytest.raises(ValueError, match="clickhouse_database"):
            validate_config_snapshot({"clickhouse_database": database})


def test_settings_reject_invalid_clickhouse_database() -> None:
    with pytest.raises(ValidationError, match="clickhouse_database"):
        Settings(_env_file=None, clickhouse_database="gateway; DROP DATABASE gateway")


def test_settings_enforce_secure_cookie_behind_https() -> None:
    with pytest.raises(ValidationError, match="session_cookie_secure"):
        Settings(
            _env_file=None,
            public_base_url="https://mcp.example.test",
            session_cookie_secure=False,
        )

    https = Settings(
        _env_file=None,
        public_base_url="https://mcp.example.test",
        session_cookie_secure=True,
    )
    assert https.session_cookie_secure is True

    http = Settings(
        _env_file=None,
        public_base_url="http://localhost:8000",
        session_cookie_secure=False,
    )
    assert http.session_cookie_secure is False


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
