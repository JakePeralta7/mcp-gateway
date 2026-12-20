"""ADR 0019 ratchet: request trust comes from the exact-pinned quoin-net.

The package is the reviewed shared implementation of address parsing, the
trusted-network matcher, the forwarded-chain walk and Host/Origin matching.
The gateway keeps only its policy (lenient configuration with host logging,
the HOP invalid-hop rule, its allowlists and its JSON error responses). This
test fails if a duplicated primitive grows back or the pin moves without a
deliberate update here.
"""

from __future__ import annotations

import ast
import logging
import re
from ipaddress import ip_address, ip_network
from pathlib import Path

import pytest
import quoin_net

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "src" / "mcp_gateway"
PYPROJECT = ROOT / "pyproject.toml"
LOCKFILE = ROOT / "uv.lock"

PIN = "quoin-net==0.1.0"
PINNED_VERSION = "0.1.0"

MIGRATED_MODULES = {
    "security/client_ip.py": {
        "InvalidEntryPolicy",
        "InvalidHopPolicy",
        "TrustedNetworks",
        "resolve_client",
    },
    "security/transport_security.py": {"host_matches", "origin_allowed", "parse_host"},
}

FORBIDDEN_LOCAL_IMPORTS = {
    "security/client_ip.py": {"ipaddress"},
}


def _source(relative_path: str) -> str:
    return (SOURCE_ROOT / relative_path).read_text(encoding="utf-8")


def _tree(relative_path: str) -> ast.Module:
    return ast.parse(_source(relative_path), filename=relative_path)


def _imported_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def _imported_quoin_symbols(tree: ast.Module) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("quoin_net"):
            symbols.update(alias.name for alias in node.names)
    return symbols


def _defined_names(tree: ast.Module) -> set[str]:
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_dependency_is_the_exact_reviewed_pin() -> None:
    assert PIN in PYPROJECT.read_text(encoding="utf-8")
    lock = LOCKFILE.read_text(encoding="utf-8")
    assert re.search(r'name = "quoin-net"\r?\nversion = "0\.1\.0"', lock), (
        "uv.lock does not resolve quoin-net 0.1.0"
    )
    assert 'specifier = "==0.1.0"' in lock


def test_installed_package_is_the_pinned_version() -> None:
    assert quoin_net.__version__ == PINNED_VERSION


@pytest.mark.parametrize(("relative_path", "symbols"), MIGRATED_MODULES.items())
def test_module_uses_the_shared_symbols(relative_path: str, symbols: set[str]) -> None:
    imported = _imported_quoin_symbols(_tree(relative_path))
    assert symbols <= imported, f"{relative_path} is missing quoin_net symbols"


@pytest.mark.parametrize(("relative_path", "modules"), FORBIDDEN_LOCAL_IMPORTS.items())
def test_module_does_not_reimplement_shared_primitives(
    relative_path: str, modules: set[str]
) -> None:
    assert not (_imported_modules(_tree(relative_path)) & modules), relative_path


def test_client_ip_module_does_not_redefine_the_matcher() -> None:
    defined = _defined_names(_tree("security/client_ip.py"))
    assert "_is_trusted" not in defined
    assert "resolve_client_ip" in defined  # the public host API stays


# --- parity oracle: the gateway implementation before ADR 0019 adoption -----


def _old_resolve_client_ip(
    peer: str | None, forwarded_for: str | None, trusted_proxies: str
) -> str | None:
    if not peer:
        return None
    if not trusted_proxies:
        return peer
    networks = []
    for entry in trusted_proxies.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            networks.append(ip_network(entry, strict=False))
        except ValueError:
            continue
    if not networks:
        return peer
    try:
        peer_addr = ip_address(peer)
    except ValueError:
        return peer
    if not any(peer_addr in net for net in networks):
        return peer
    if not forwarded_for:
        return peer
    last: str | None = None
    for hop in reversed([h.strip() for h in forwarded_for.split(",") if h.strip()]):
        try:
            addr = ip_address(hop)
        except ValueError:
            return hop
        last = str(addr)
        if not any(addr in net for net in networks):
            return str(addr)
    return last or peer


RESOLUTION_CASES = [
    ("203.0.113.1", None, ""),
    ("203.0.113.1", "192.0.2.5, 203.0.113.1", ""),
    ("203.0.113.1", "192.0.2.5", "10.0.0.0/8"),
    ("10.0.0.1", None, "10.0.0.0/8"),
    ("10.0.0.1", "203.0.113.5", "10.0.0.0/8"),
    ("10.0.0.1", "203.0.113.5, 10.0.0.2", "10.0.0.0/8"),
    ("10.0.0.1", "192.168.1.1, 10.0.0.2", "10.0.0.0/8,192.168.0.0/16"),
    ("10.0.0.1", "203.0.113.5, 10.0.0.2, 10.0.0.3", "10.0.0.0/8"),
    ("10.0.0.1", "not-an-ip", "10.0.0.0/8"),
    ("10.0.0.1", "203.0.113.5, not-an-ip", "10.0.0.0/8"),
    ("10.0.0.1", " , ", "10.0.0.0/8"),
    ("unknown", "203.0.113.5", "10.0.0.0/8"),
    ("10.0.0.1", "2001:db8::1", "10.0.0.0/8"),
    ("2001:db8::2", "2001:db8::1", "2001:db8::/32"),
    ("10.0.0.1", "203.0.113.5", "bogus"),
    ("10.0.0.1", "203.0.113.5", "10.0.0.0/8, bogus"),
    ("10.0.0.1/8", "203.0.113.5", "10.0.0.1/8"),
    ("10.0.0.1", "10.0.0.1, 203.0.113.5", "10.0.0.0/8"),
]


@pytest.mark.parametrize(("peer", "xff", "trusted"), RESOLUTION_CASES)
def test_resolution_matches_the_pre_adoption_gateway(
    peer: str | None, xff: str | None, trusted: str
) -> None:
    from mcp_gateway.security.client_ip import resolve_client_ip

    assert resolve_client_ip(peer, xff, trusted) == _old_resolve_client_ip(peer, xff, trusted)


def test_invalid_entries_are_skipped_and_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from mcp_gateway.security import client_ip

    spec = "10.0.0.0/8, bogus, 192.168.0.0/16"
    with caplog.at_level(logging.WARNING, logger=client_ip.__name__):
        assert client_ip.resolve_client_ip("10.0.0.1", "203.0.113.5", spec) == "203.0.113.5"
        assert client_ip.resolve_client_ip("10.0.0.1", "203.0.113.5", spec) == "203.0.113.5"
    warnings = [r for r in caplog.records if "Ignoring invalid trusted_proxies entry" in r.message]
    assert len(warnings) == 1  # lru-cached by the raw spec string
    assert "'bogus'" in warnings[0].message


def test_valid_entries_log_nothing(caplog: pytest.LogCaptureFixture) -> None:
    from mcp_gateway.security import client_ip

    with caplog.at_level(logging.WARNING, logger=client_ip.__name__):
        client_ip.resolve_client_ip("10.0.0.1", "203.0.113.5", "10.0.0.0/8, 192.168.0.0/16")
    assert not caplog.records


def test_scope_resolution_joins_repeated_headers() -> None:
    from mcp_gateway.security.client_ip import client_ip_from_scope

    scope = {
        "client": ("10.0.0.1", 1234),
        "headers": [
            (b"x-forwarded-for", b"203.0.113.5"),
            (b"x-forwarded-for", b"10.0.0.2"),
        ],
    }
    assert client_ip_from_scope(scope, "10.0.0.0/8") == _old_resolve_client_ip(
        "10.0.0.1", "203.0.113.5, 10.0.0.2", "10.0.0.0/8"
    )


# --- Host/Origin parity -----------------------------------------------------


def _old_host_without_port(host: str) -> str:
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return host
        return host[1:end]
    if host.count(":") == 1:
        return host.split(":", 1)[0]
    return host


def _old_allowed_without_port(allowed_host: str) -> str:
    if allowed_host.startswith("[") and allowed_host.endswith("]"):
        return allowed_host[1:-1]
    return allowed_host


def _old_host_matches(request_host: str, allowed_host: str) -> bool:
    if allowed_host.startswith("*."):
        suffix = allowed_host[1:]
        return request_host == suffix[1:] or request_host.endswith(suffix)
    return request_host == allowed_host


def _old_host_allowed(host: str, allowed_hosts: list[str]) -> bool:
    host_no_port = _old_host_without_port(host)
    return any(
        _old_host_matches(host, allowed)
        or _old_host_matches(host_no_port, _old_allowed_without_port(allowed))
        for allowed in allowed_hosts
    )


HOST_CASES = [
    (["::1"], "[::1]:8000"),
    (["::1"], "[::1]"),
    (["::1"], "::1"),
    (["::1"], "[::1]:9000"),
    (["[::1]:8000"], "[::1]:8000"),
    (["[::1]:8000"], "[::1]:9000"),
    (["[::1]"], "[::1]:9000"),
    (["localhost"], "localhost:8000"),
    (["localhost"], "localhost"),
    (["localhost:8000"], "localhost:9000"),
    (["localhost", "127.0.0.1"], "[::1]:8000"),
    (["*.example.com"], "api.example.com:8000"),
    (["*.example.com"], "example.com:8000"),
    (["*.example.com"], "badexample.com:8000"),
    (["::1"], "[::1"),
    ([], "localhost"),
    (["localhost"], "notlocalhost"),
]


@pytest.mark.parametrize(("allowed_hosts", "host"), HOST_CASES)
def test_host_matching_matches_the_pre_adoption_gateway(
    allowed_hosts: list[str], host: str
) -> None:
    from mcp_gateway.security.transport_security import TransportSecurityMiddleware

    assert quoin_net.host_matches(host, allowed_hosts) == _old_host_allowed(host, allowed_hosts)
    assert TransportSecurityMiddleware._host_without_port(host) == _old_host_without_port(host)


ORIGIN_CASES = [
    (["http://127.0.0.1:8000"], "http://127.0.0.1:8000"),
    (["http://127.0.0.1:8000"], "http://127.0.0.1:8001"),
    (["https://example.com"], "https://example.com"),
    (["https://example.com"], "http://example.com"),
    (["https://example.com"], "https://other.example.com"),
    ([], "https://example.com"),
]


@pytest.mark.parametrize(("allowed", "origin"), ORIGIN_CASES)
def test_origin_allowlist_is_exact_for_canonical_values(allowed: list[str], origin: str) -> None:
    assert quoin_net.origin_allowed(origin, allowed) == (origin in allowed)


def test_origin_matching_normalizes_default_ports_and_case() -> None:
    # The package compares normalized (scheme, host, port) tuples; this is
    # the documented quoin-net semantic adopted in place of raw string
    # equality. The allowlist stays exact -- no wildcard.
    assert quoin_net.origin_allowed("https://example.com:443", ["https://example.com"])
    assert quoin_net.origin_allowed("HTTPS://EXAMPLE.COM", ["https://example.com:443"])
    assert not quoin_net.origin_allowed("https://example.com", ["https://*.example.com"])


# --- ASGI proxy-header adapter ----------------------------------------------


async def _run_proxy_headers(scope: dict, trusted_proxies: str) -> dict:
    from mcp_gateway.security.proxy_headers import ProxyHeadersMiddleware

    captured: dict = {}

    async def app(inner_scope, receive, send) -> None:
        captured.update(inner_scope)

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        return None

    middleware = ProxyHeadersMiddleware(app, trusted_proxies=trusted_proxies)
    await middleware(scope, receive, send)
    return captured


def _http_scope(*, client=("10.0.0.1", 4321), headers=(), scheme="http", type_="http") -> dict:
    return {
        "type": type_,
        "method": "GET",
        "path": "/mcp/test",
        "scheme": scheme,
        "client": client,
        "headers": list(headers),
        "server": ("testserver", 80),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trusted", "headers", "expected_client", "expected_scheme"),
    [
        # Trusted peer + single hop: the hop becomes the client.
        ("10.0.0.0/8", [(b"x-forwarded-for", b"203.0.113.5")], "203.0.113.5", "http"),
        # Untrusted peer: nothing is honoured.
        ("10.1.1.1/32", [(b"x-forwarded-for", b"203.0.113.5")], "10.0.0.1", "http"),
        # Empty setting: trust nobody, the documented default.
        ("", [(b"x-forwarded-for", b"203.0.113.5")], "10.0.0.1", "http"),
        # Right-to-left walk skips trusted hops.
        (
            "10.0.0.0/8",
            [(b"x-forwarded-for", b"203.0.113.5, 10.0.0.2")],
            "203.0.113.5",
            "http",
        ),
        # All hops trusted: leftmost is the original caller.
        (
            "10.0.0.0/8,192.168.0.0/16",
            [(b"x-forwarded-for", b"192.168.1.1, 10.0.0.2")],
            "192.168.1.1",
            "http",
        ),
        # HOP: a malformed hop is the client boundary, never skipped.
        ("10.0.0.0/8", [(b"x-forwarded-for", b"203.0.113.5, not-an-ip")], "not-an-ip", "http"),
        # WHOLE scheme semantics: one known scheme value.
        ("10.0.0.0/8", [(b"x-forwarded-proto", b"https")], "10.0.0.1", "https"),
        # Comma-joined proto is ambiguous and rejected.
        ("10.0.0.0/8", [(b"x-forwarded-proto", b"https, http")], "10.0.0.1", "http"),
        # Unknown scheme is rejected.
        ("10.0.0.0/8", [(b"x-forwarded-proto", b"ftp")], "10.0.0.1", "http"),
    ],
)
async def test_proxy_headers_adapter_scope_table(
    trusted: str, headers: list, expected_client: str, expected_scheme: str
) -> None:
    scope = await _run_proxy_headers(_http_scope(headers=headers), trusted)
    assert scope["client"][0] == expected_client
    assert scope["scheme"] == expected_scheme


@pytest.mark.asyncio
async def test_proxy_headers_adapter_maps_websocket_scheme() -> None:
    scope = await _run_proxy_headers(
        _http_scope(
            type_="websocket",
            headers=[(b"x-forwarded-proto", b"https")],
        ),
        "10.0.0.0/8",
    )
    assert scope["scheme"] == "wss"


@pytest.mark.asyncio
async def test_proxy_headers_adapter_ignores_lifespan() -> None:
    scope = {"type": "lifespan", "client": ("10.0.0.1", 1), "headers": []}
    captured = await _run_proxy_headers(scope, "10.0.0.0/8")
    assert captured["client"] == ("10.0.0.1", 1)


def test_proxy_headers_is_added_first_and_runs_innermost() -> None:
    # Starlette's add_middleware prepends: the first spec added (highest order)
    # is innermost at request time, the last added (lowest order) outermost.
    from mcp_gateway.middleware.registry import middleware_specs

    specs = middleware_specs()
    assert specs[0].name == "proxy_headers"
    assert specs[0].order > max(spec.order for spec in specs[1:])
    assert specs[-1].name == "no_store"
    assert specs[-1].order < min(spec.order for spec in specs[:-1])


def test_uvicorn_proxy_layer_is_disabled_in_both_launchers() -> None:
    main_source = (SOURCE_ROOT / "main.py").read_text(encoding="utf-8")
    assert "proxy_headers=False" in main_source
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "--no-proxy-headers" in dockerfile
