"""Service-free security unit tests relocated from tests/e2e/test_security.py."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.auth.sessions import _PURGE_INTERVAL_SECONDS, _maybe_purge_expired
from app.mcps.primitives import ParsedToolName, parse_namespaced_tool_name
from app.mcps.runtime import (
    ContainerConfig,
    DockerContainerRuntime,
    validate_env_vars,
)
from app.security.client_ip import resolve_client_ip
from app.security.ssrf import check_webhook_url, is_reserved_ip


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
        ip = resolve_client_ip("10.0.0.1", "192.168.1.1, 10.0.0.2", "10.0.0.0/8,192.168.0.0/16")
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
    """M2: the namespace codec splits left, not right."""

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
        parsed = parse_namespaced_tool_name(name)
        assert parsed == (ParsedToolName(*expected) if expected else None)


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


def _assert_resource_limits(argv: list[str], *, memory_mb: int, cpus: float, pids: int) -> None:
    assert "--memory" in argv
    assert argv[argv.index("--memory") + 1] == f"{memory_mb}m"
    assert "--cpus" in argv
    assert argv[argv.index("--cpus") + 1] == str(cpus)
    assert "--pids-limit" in argv
    assert argv[argv.index("--pids-limit") + 1] == str(pids)


def _set_resource_limits(
    monkeypatch: pytest.MonkeyPatch, *, memory_mb: int, cpus: float, pids: int
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "mcp_memory_limit_mb", memory_mb)
    monkeypatch.setattr(settings, "mcp_cpus_limit", cpus)
    monkeypatch.setattr(settings, "mcp_pids_limit", pids)


def test_container_resource_limits_in_docker_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify configured resource limits are always included in docker run."""
    _set_resource_limits(monkeypatch, memory_mb=512, cpus=1.5, pids=256)

    argv = DockerContainerRuntime().run_argv(ContainerConfig(image="test:latest"), "test")
    _assert_resource_limits(argv, memory_mb=512, cpus=1.5, pids=256)


def test_container_resource_limits_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative case: zero limits omit the corresponding docker flags."""
    _set_resource_limits(monkeypatch, memory_mb=0, cpus=0, pids=0)

    argv = DockerContainerRuntime().run_argv(ContainerConfig(image="test:latest"), "test")
    assert "--memory" not in argv
    assert "--cpus" not in argv
    assert "--pids-limit" not in argv


@pytest.mark.parametrize("flag", ["--memory", "--cpus", "--pids-limit"])
def test_resource_limit_assertions_are_non_vacuous(
    flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Break probe: a missing limit flag is rejected by the assertions."""
    _set_resource_limits(monkeypatch, memory_mb=512, cpus=1.5, pids=256)

    argv = DockerContainerRuntime().run_argv(ContainerConfig(image="test:latest"), "test")
    _assert_resource_limits(argv, memory_mb=512, cpus=1.5, pids=256)
    broken = list(argv)
    index = broken.index(flag)
    del broken[index : index + 2]
    with pytest.raises(AssertionError, match=flag):
        _assert_resource_limits(broken, memory_mb=512, cpus=1.5, pids=256)


class TestSessionPurgeOnAccess:
    """M3: Expired sessions purged lazily on access, throttled to ~5min intervals."""

    @pytest.mark.asyncio
    async def test_maybe_purge_expired_throttled(self) -> None:
        """_maybe_purge_expired throttles calls to interval window."""
        import app.auth.sessions as sessions_module

        original = sessions_module._last_purge_monotonic
        try:
            sessions_module._last_purge_monotonic = None
            mock_db = AsyncMock(spec=AsyncSession)
            with patch(
                "app.auth.sessions.purge_expired_sessions",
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


class TestTransportHostParsing:
    """GT4: bracket-aware Host parsing in TransportSecurityMiddleware.

    ``[::1]:8000`` used to mangle to ``"["`` via ``host.split(":")[0]``, so
    IPv6-loopback MCP clients were 403'd. The ``*.example.com`` bare-match
    behaviour is deliberately left unchanged (brief) and pinned below.
    """

    @staticmethod
    async def _dispatch_status(allowed_hosts: list[str], host: str) -> int:
        from app.security.transport_security import TransportSecurityMiddleware

        async def _app(scope, receive, send) -> None:  # pragma: no cover - unused
            return None

        middleware = TransportSecurityMiddleware(
            _app,
            allowed_origins=["http://127.0.0.1:8000"],
            allowed_hosts=allowed_hosts,
        )
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/mcp/test",
            "query_string": b"",
            "scheme": "http",
            "server": ("testserver", 80),
            "headers": [(b"host", host.encode())],
        }
        request = Request(scope)

        async def call_next(_request: Request) -> JSONResponse:
            return JSONResponse({"ok": True})

        response = await middleware.dispatch(request, call_next)
        return response.status_code

    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("[::1]:8000", "::1"),
            ("[::1]", "::1"),
            ("::1", "::1"),
            ("localhost:8000", "localhost"),
            ("localhost", "localhost"),
            ("127.0.0.1:8000", "127.0.0.1"),
            ("[::1", "[::1"),
        ],
    )
    def test_host_without_port_table(self, host: str, expected: str) -> None:
        from app.security.transport_security import TransportSecurityMiddleware

        assert TransportSecurityMiddleware._host_without_port(host) == expected

    @pytest.mark.parametrize(
        ("allowed_hosts", "host", "expected_status"),
        [
            (["::1"], "[::1]:8000", 200),
            (["::1"], "[::1]", 200),
            (["::1"], "::1", 200),
            (["::1"], "[::1]:9000", 200),
            (["[::1]:8000"], "[::1]:8000", 200),
            (["[::1]:8000"], "[::1]:9000", 403),
            (["[::1]"], "[::1]:9000", 200),
            (["localhost"], "localhost:8000", 200),
            (["localhost:8000"], "localhost:9000", 403),
            # Without ::1 in the allowlist, IPv6 loopback stays rejected.
            (["localhost", "127.0.0.1"], "[::1]:8000", 403),
            (["*.example.com"], "api.example.com:8000", 200),
            # Characterization pin: *.example.com also matches the bare
            # domain. Left unchanged per GT4 brief (not touched by this fix).
            (["*.example.com"], "example.com:8000", 200),
            (["*.example.com"], "badexample.com:8000", 403),
            # Malformed bracketed host fails closed.
            (["::1"], "[::1", 403),
        ],
    )
    async def test_host_dispatch_table(
        self, allowed_hosts: list[str], host: str, expected_status: int
    ) -> None:
        assert await self._dispatch_status(allowed_hosts, host) == expected_status

    async def test_ipv6_loopback_allowed_by_default_settings(self) -> None:
        from app.config import Settings

        allowed = Settings(_env_file=None).allowed_hosts
        assert "::1" in allowed
        assert await self._dispatch_status(allowed, "[::1]:8000") == 200

    def test_allowed_hosts_defaults_include_ipv6_loopback(self) -> None:
        from app.config import Settings
        from app.config_registry import STATIC_DEFAULTS

        settings = Settings(_env_file=None)
        assert "::1" in settings.allowed_hosts
        assert STATIC_DEFAULTS["allowed_hosts"] == settings.allowed_hosts
