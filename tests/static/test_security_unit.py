"""Service-free security unit tests relocated from tests/e2e/test_security.py."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.auth.sessions import _PURGE_INTERVAL_SECONDS, _maybe_purge_expired
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    DockerContainerRuntime,
    validate_env_vars,
)
from mcp_gateway.proxy.gatekeeper import _parse_tool_name
from mcp_gateway.security.client_ip import resolve_client_ip
from mcp_gateway.security.ssrf import check_webhook_url, is_reserved_ip


class TestClientIPResolution:
    """H3: Resolve real client IP from XFF when peer is trusted."""

    def test_resolve_client_ip_direct_peer_no_xff(self) -> None:
        """Direct client, no XFF header: use peer address."""
        ip = resolve_client_ip("203.0.113.1", None, "")
        assert ip == "203.0.113.1"

    def test_resolve_client_ip_direct_peer_with_xff_no_trust(self) -> None:
        """Direct client (not in trust list) with XFF: ignore XFF, use peer."""
        ip = resolve_client_ip("203.0.113.1", "192.0.2.5, 203.0.113.1", "")
        assert ip == "203.0.113.1"

    def test_resolve_client_ip_trusted_proxy_single_xf(self) -> None:
        """Peer is trusted, XFF has one address: rightmost untrusted -> use it."""
        ip = resolve_client_ip("10.0.0.1", "203.0.113.5", "10.0.0.0/8")
        assert ip == "203.0.113.5"

    def test_resolve_client_ip_trusted_chain_multi_hop(self) -> None:
        """Multiple trusted hops in XFF: first untrusted from the right wins."""
        ip = resolve_client_ip("10.0.0.1", "203.0.113.5, 10.0.0.2", "10.0.0.0/8")
        assert ip == "203.0.113.5"

    def test_resolve_client_ip_all_trusted_chain(self) -> None:
        """All hops in XFF are trusted: use leftmost."""
        ip = resolve_client_ip(
            "10.0.0.1", "192.168.1.1, 10.0.0.2", "10.0.0.0/8,192.168.0.0/16"
        )
        assert ip == "192.168.1.1"


class TestSSRFProtection:
    """H7: SSRF guards on webhook URLs (pure check_webhook_url layer)."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://localhost:8000/hook",
            "https://api.example.com/webhook",
        ],
    )
    def test_check_webhook_url_hostname_accepted_at_check_time(self, url: str) -> None:
        """Hostname (not literal IP) is accepted at check time, screened at dispatch."""
        assert check_webhook_url(url) is None

    def test_check_webhook_url_rejects_127_0_0_1(self) -> None:
        """127.0.0.1 is rejected (loopback)."""
        error = check_webhook_url("http://127.0.0.1:8000/hook")
        assert error is not None
        assert "reserved" in error

    def test_check_webhook_url_rejects_private_ranges(self) -> None:
        """RFC1918 addresses rejected (10/8, 172.16/12, 192.168/16)."""
        for addr in ["10.0.0.1", "172.16.0.1", "192.168.1.1"]:
            error = check_webhook_url(f"http://{addr}:8000/hook")
            assert error is not None, f"{addr} should be rejected"

    def test_is_reserved_ip_ipv4_mapped_ipv6(self) -> None:
        """IPv4-mapped IPv6 loopback is detected as reserved."""
        from ipaddress import IPv6Address

        assert is_reserved_ip(IPv6Address("::ffff:127.0.0.1"))

    def test_check_webhook_url_rejects_no_scheme(self) -> None:
        """No scheme returns error."""
        assert check_webhook_url("example.com/hook") is not None

    def test_check_webhook_url_rejects_embedded_credentials(self) -> None:
        """Embedded user:pass rejected."""
        error = check_webhook_url("http://user:pass@example.com/hook")
        assert error is not None
        assert "credential" in error

    def test_check_webhook_url_rejects_invalid_port(self) -> None:
        """Invalid port syntax rejected."""
        assert check_webhook_url("http://example.com:invalid/hook") is not None

    def test_check_webhook_url_rejects_too_long(self) -> None:
        """URL exceeding max length rejected."""
        long_url = "http://example.com/" + "a" * 3000
        assert check_webhook_url(long_url) is not None


class TestToolNameParsing:
    """M2: _parse_tool_name uses split (left-split) not rsplit."""

    @pytest.mark.parametrize(
        "name,expected",
        [
            ("workspace__mcp__tool_name", ("workspace", "mcp", "tool_name")),
            ("ws__mcp__do__thing", ("ws", "mcp", "do__thing")),
            ("ws__mcp", None),
            ("tool_only", None),
            ("", None),
        ],
    )
    def test_parse_tool_name_table(self, name: str, expected) -> None:
        assert _parse_tool_name(name) == expected


class TestEnvFileValidation:
    """M4: Environment variable injection is prevented."""

    def test_validate_env_vars_with_newline_rejected(self) -> None:
        env_vars = {
            "NORMAL_VAR": "value",
            "INJECTED": "value\nINJECTED_VAR=pwned",
        }
        with pytest.raises(ValueError, match="newline"):
            validate_env_vars(env_vars)

    def test_validate_env_vars_with_nul_rejected(self) -> None:
        env_vars = {
            "NORMAL_VAR": "value",
            "INJECTED": "value\x00INJECTED_VAR=pwned",
        }
        with pytest.raises(ValueError, match="NUL"):
            validate_env_vars(env_vars)

    def test_validate_env_vars_key_with_equals_rejected(self) -> None:
        env_vars = {
            "BAD=KEY": "value",
            "NORMAL_VAR": "value",
        }
        with pytest.raises(ValueError, match="key contains"):
            validate_env_vars(env_vars)

    @pytest.mark.parametrize(
        "env_vars",
        [
            {
                "NORMAL_VAR": "normal_value",
                "WITH_UNDERSCORE": "value_123",
                "ALL_CAPS": "VALUE",
            },
            {
                "VAR_WITH_SPACES": "hello world",
                "VAR_WITH_DASHES": "value-123",
                "VAR_WITH_SLASHES": "/path/to/file",
            },
        ],
    )
    def test_validate_env_vars_valid_accepted(self, env_vars: dict[str, str]) -> None:
        """M4: validate_env_vars accepts valid env vars / safe special chars."""
        validate_env_vars(env_vars)


def test_container_resource_limits_in_docker_run() -> None:
    """Verify resource limits are included in docker run command."""
    from mcp_gateway.config import settings

    runtime = DockerContainerRuntime()
    cfg = ContainerConfig(image="test:latest")
    argv = runtime.run_argv(cfg, "test-container")

    if settings.mcp_memory_limit_mb > 0:
        assert "--memory" in argv
        mem_idx = argv.index("--memory")
        assert f"{settings.mcp_memory_limit_mb}m" == argv[mem_idx + 1]

    if settings.mcp_cpus_limit > 0:
        assert "--cpus" in argv
        cpus_idx = argv.index("--cpus")
        assert str(settings.mcp_cpus_limit) == argv[cpus_idx + 1]

    if settings.mcp_pids_limit > 0:
        assert "--pids-limit" in argv
        pids_idx = argv.index("--pids-limit")
        assert str(settings.mcp_pids_limit) == argv[pids_idx + 1]


class TestSessionPurgeOnAccess:
    """M3: Expired sessions purged lazily on access, throttled to ~5min intervals."""

    @pytest.mark.asyncio
    async def test_maybe_purge_expired_throttled(self) -> None:
        """_maybe_purge_expired throttles calls to interval window."""
        import mcp_gateway.auth.sessions as sessions_module

        original = sessions_module._last_purge_monotonic
        try:
            sessions_module._last_purge_monotonic = None
            mock_db = AsyncMock(spec=AsyncSession)
            with patch(
                "mcp_gateway.auth.sessions.purge_expired_sessions",
                new_callable=AsyncMock,
            ) as mock_purge:
                await _maybe_purge_expired(mock_db)
                assert mock_purge.call_count == 1

                # Second call immediately after: within throttle window.
                await _maybe_purge_expired(mock_db)
                assert mock_purge.call_count == 1

                # Advance past the interval: purge runs again.
                sessions_module._last_purge_monotonic = time.monotonic() - (
                    _PURGE_INTERVAL_SECONDS + 1
                )
                await _maybe_purge_expired(mock_db)
                assert mock_purge.call_count == 2
        finally:
            sessions_module._last_purge_monotonic = original
