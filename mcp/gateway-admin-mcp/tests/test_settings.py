"""Settings: environment-only configuration, secure defaults and secret hygiene."""

from __future__ import annotations

import dataclasses

import pytest

from gateway_admin_mcp.server import Settings, env_bool, load_settings


def base_env(**overrides: str) -> dict[str, str]:
    env = {
        "MCP_GATEWAY_URL": "https://gateway.invalid",
        "MCP_GATEWAY_API_TOKEN": "mcpapi_fake-token",
    }
    env.update(overrides)
    return {key: value for key, value in env.items() if value is not None}


class TestLoadSettings:
    def test_defaults(self) -> None:
        settings = load_settings(base_env())
        assert settings == Settings(
            url="https://gateway.invalid",
            api_token=settings.api_token,
            timeout=30.0,
            read_only=True,
            token_write_scope=False,
            max_rows=100,
            allow_insecure_http=False,
            allow_private_network=False,
        )
        assert settings.api_token.get_secret_value() == "mcpapi_fake-token"

    def test_full_custom(self) -> None:
        settings = load_settings(
            base_env(
                MCP_GATEWAY_TIMEOUT="60",
                MCP_GATEWAY_READ_ONLY="false",
                MCP_GATEWAY_TOKEN_WRITE_SCOPE="true",
                MCP_GATEWAY_MAX_ROWS="250",
                MCP_GATEWAY_ALLOW_INSECURE_HTTP="true",
                MCP_GATEWAY_ALLOW_PRIVATE_NETWORK="1",
            )
        )
        assert settings.timeout == 60.0
        assert settings.read_only is False
        assert settings.token_write_scope is True
        assert settings.writes_enabled is True
        assert settings.max_rows == 250
        assert settings.allow_insecure_http is True
        assert settings.allow_private_network is True

    def test_fractional_timeout(self) -> None:
        assert load_settings(base_env(MCP_GATEWAY_TIMEOUT="2.5")).timeout == 2.5

    def test_url_trailing_slash_stripped(self) -> None:
        assert load_settings(base_env(MCP_GATEWAY_URL="https://gateway.invalid/")).url == (
            "https://gateway.invalid"
        )

    def test_missing_url_raises_naming_the_variable(self) -> None:
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_URL"):
            load_settings({"MCP_GATEWAY_API_TOKEN": "mcpapi_fake-token"})

    def test_missing_token_raises_naming_the_variable(self) -> None:
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_API_TOKEN"):
            load_settings({"MCP_GATEWAY_URL": "https://gateway.invalid"})

    def test_blank_values_raise(self) -> None:
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_URL"):
            load_settings(base_env(MCP_GATEWAY_URL="  "))
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_API_TOKEN"):
            load_settings(base_env(MCP_GATEWAY_API_TOKEN=""))

    @pytest.mark.parametrize("value", ["true", "TRUE", "1", "Yes", "on"])
    def test_bool_true_variants(self, value: str) -> None:
        assert load_settings(base_env(MCP_GATEWAY_READ_ONLY=value)).read_only is True

    @pytest.mark.parametrize("value", ["false", "FALSE", "0", "No", "off"])
    def test_bool_false_variants(self, value: str) -> None:
        assert load_settings(base_env(MCP_GATEWAY_READ_ONLY=value)).read_only is False

    def test_invalid_bool_names_the_variable(self) -> None:
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_READ_ONLY"):
            load_settings(base_env(MCP_GATEWAY_READ_ONLY="maybe"))

    @pytest.mark.parametrize("value", ["abc", "0", "-1", "nan", "inf", "121"])
    def test_invalid_timeout_raises(self, value: str) -> None:
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_TIMEOUT"):
            load_settings(base_env(MCP_GATEWAY_TIMEOUT=value))

    @pytest.mark.parametrize("value", ["0", "-1", "abc"])
    def test_invalid_max_rows_raises(self, value: str) -> None:
        with pytest.raises(RuntimeError, match="MCP_GATEWAY_MAX_ROWS"):
            load_settings(base_env(MCP_GATEWAY_MAX_ROWS=value))

    def test_max_rows_accepts_padding(self) -> None:
        assert load_settings(base_env(MCP_GATEWAY_MAX_ROWS="  7 ")).max_rows == 7

    def test_read_only_default_and_explicit(self) -> None:
        assert load_settings(base_env()).read_only is True
        assert load_settings(base_env(MCP_GATEWAY_READ_ONLY="true")).read_only is True
        assert load_settings(base_env(MCP_GATEWAY_READ_ONLY="0")).read_only is False

    def test_token_write_scope_defaults_false(self) -> None:
        assert load_settings(base_env()).token_write_scope is False
        assert load_settings(base_env(MCP_GATEWAY_TOKEN_WRITE_SCOPE="true")).token_write_scope

    @pytest.mark.parametrize(
        ("read_only", "write_scope", "expected"),
        [
            ("true", "false", False),
            ("true", "true", False),
            ("false", "false", False),
            ("false", "true", True),
        ],
    )
    def test_writes_need_both_switches(
        self, read_only: str, write_scope: str, expected: bool
    ) -> None:
        settings = load_settings(
            base_env(
                MCP_GATEWAY_READ_ONLY=read_only,
                MCP_GATEWAY_TOKEN_WRITE_SCOPE=write_scope,
            )
        )
        assert settings.writes_enabled is expected

    def test_api_token_is_not_in_repr_or_str(self) -> None:
        settings = load_settings(base_env(MCP_GATEWAY_API_TOKEN="mcpapi_super-secret"))
        assert "mcpapi_super-secret" not in repr(settings)
        assert "mcpapi_super-secret" not in str(settings)

    def test_settings_frozen(self) -> None:
        settings = load_settings(base_env())
        with pytest.raises(dataclasses.FrozenInstanceError):
            settings.url = "other"  # type: ignore[misc]


class TestEnvBool:
    def test_unset_returns_default(self) -> None:
        assert env_bool("NOPE", {}, True) is True
        assert env_bool("NOPE", {}, False) is False

    def test_blank_returns_default(self) -> None:
        assert env_bool("NOPE", {"NOPE": ""}, True) is True
