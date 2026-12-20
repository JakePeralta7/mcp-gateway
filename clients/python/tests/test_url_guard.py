"""The URL guard: origin pinning and private-network blocking."""

from __future__ import annotations

from collections.abc import Callable, Iterable

import pytest
from pydantic import SecretStr

from mcp_gateway_client.client import McpGatewayClient
from mcp_gateway_client.errors import ConfigurationError, PluginError
from mcp_gateway_client.plugins.builtin import UrlGuardPlugin
from mcp_gateway_client.testing import FakeTransport, make_response

TOKEN = "mcpapi_0123456789abcdef0123456789abcdef"
PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:4700:4700::1111"

Resolver = Callable[[str], Iterable[str]]


def _resolver(*answers: str) -> Resolver:
    def resolve(_hostname: str) -> Iterable[str]:
        return answers

    return resolve


def _guard(
    base_url: str = "https://gateway.example",
    *,
    allow_private_network: bool = False,
    resolver: Resolver | None = None,
) -> UrlGuardPlugin:
    return UrlGuardPlugin(
        base_url,
        allow_private_network=allow_private_network,
        resolver=resolver if resolver is not None else _resolver(PUBLIC_V4),
    )


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "api.localhost",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "0x7f000001",
        "0177.0.0.1",
        "2130706433",
        "127.1",
        "[::1]",
        "[::ffff:127.0.0.1]",
        "[fe80::1]",
        "[fc00::1]",
        "[::]",
    ],
)
def test_private_loopback_link_local_and_internal_hosts_are_blocked(host: str) -> None:
    with pytest.raises(ConfigurationError):
        _guard(f"https://{host}")


@pytest.mark.parametrize("scheme", ["ftp", "file", "ws", "gopher"])
def test_non_http_schemes_are_blocked(scheme: str) -> None:
    with pytest.raises(ConfigurationError):
        _guard(f"{scheme}://gateway.example")


def test_userinfo_is_blocked_in_the_base_url_and_in_a_request_url() -> None:
    with pytest.raises(ConfigurationError):
        _guard("https://user:pass@gateway.example")
    guard = _guard()
    with pytest.raises(ConfigurationError):
        guard.validate_url("https://user@gateway.example/api/v1/me")


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/api/v1/me",
        "https://gateway.example.evil.example/api/v1/me",
        "https://gateway.example:8443/api/v1/me",
        "http://gateway.example/api/v1/me",
        "ftp://gateway.example/api/v1/me",
        "https://gateway.example@evil.example/api/v1/me",
    ],
)
def test_a_url_outside_the_pinned_origin_is_rejected(url: str) -> None:
    with pytest.raises(ConfigurationError):
        _guard().validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://gateway.example/api/v1/me",
        "https://gateway.example:443/api/v1/me",
    ],
)
def test_the_configured_origin_is_accepted(url: str) -> None:
    _guard().validate_url(url)


@pytest.mark.parametrize(
    "answers",
    [
        (),
        ("10.0.0.1",),
        ("::1",),
        ("::ffff:127.0.0.1",),
        ("fe80::1",),
        (PUBLIC_V4, "10.0.0.1"),
    ],
    ids=["empty", "private", "loopback-v6", "mapped-private", "link-local", "mixed"],
)
def test_resolution_fails_closed_unless_every_answer_is_public(
    answers: tuple[str, ...],
) -> None:
    with pytest.raises(ConfigurationError):
        _guard(resolver=_resolver(*answers))


def test_public_v4_and_v6_answers_pass() -> None:
    guard = _guard(resolver=_resolver(PUBLIC_V4, PUBLIC_V6))
    guard.validate_url("https://gateway.example/api/v1/me")


def test_the_resolver_is_checked_again_on_every_request() -> None:
    answers = iter([PUBLIC_V4, "10.0.0.1"])
    guard = _guard(resolver=lambda _hostname: [next(answers)])
    with pytest.raises(ConfigurationError):
        guard.validate_url("https://gateway.example/api/v1/me")


def test_resolver_exceptions_fail_closed() -> None:
    def explode(_hostname: str) -> Iterable[str]:
        raise RuntimeError("dns exploded")

    with pytest.raises(ConfigurationError, match="RuntimeError"):
        _guard(resolver=explode)


def test_invalid_resolver_answers_fail_closed() -> None:
    with pytest.raises(ConfigurationError, match="invalid address"):
        _guard(resolver=_resolver("not-an-address"))


@pytest.mark.parametrize(
    "base_url",
    ["https://127.0.0.1:8443", "https://localhost:8443", "https://[::1]:8443"],
)
def test_private_network_access_requires_the_explicit_opt_in(base_url: str) -> None:
    with pytest.raises(ConfigurationError):
        _guard(base_url)
    guard = _guard(base_url, allow_private_network=True)
    guard.validate_url(f"{base_url}/api/v1/me")


def test_the_opt_in_does_not_disable_origin_pinning() -> None:
    guard = _guard("https://127.0.0.1:8443", allow_private_network=True)
    with pytest.raises(ConfigurationError):
        guard.validate_url("https://127.0.0.1:9999/api/v1/me")
    with pytest.raises(ConfigurationError):
        guard.validate_url("https://evil.example/api/v1/me")


def test_the_client_installs_the_guard_before_the_transport() -> None:
    answers = iter([PUBLIC_V4, "10.0.0.1"])
    transport = FakeTransport([make_response(200, {"columns": []})])
    client = McpGatewayClient(
        "https://gateway.example",
        SecretStr(TOKEN),
        transport=transport,
        resolver=lambda _hostname: [next(answers)],
    )
    # A plugin failure is wrapped as PluginError by the chain; the guard's
    # message (and its cause) still name the blocked address.
    with pytest.raises(PluginError, match="url_guard") as caught:
        client.execute("getAdminAuditColumns")
    assert "10.0.0.1" in str(caught.value)
    assert isinstance(caught.value.__cause__, ConfigurationError)
    assert transport.requests == []


def test_private_network_is_rejected_by_default_at_the_client() -> None:
    with pytest.raises(ConfigurationError):
        McpGatewayClient(
            "https://127.0.0.1:8443",
            SecretStr(TOKEN),
            transport=FakeTransport(),
        )


def test_the_private_network_opt_in_reaches_the_transport() -> None:
    transport = FakeTransport([make_response(200, {"columns": []})])
    client = McpGatewayClient(
        "https://127.0.0.1:8443",
        SecretStr(TOKEN),
        transport=transport,
        allow_private_network=True,
    )
    result = client.execute("getAdminAuditColumns")
    assert result.status == 200
    assert transport.requests[0].url == "https://127.0.0.1:8443/api/v1/admin/audit/columns"
