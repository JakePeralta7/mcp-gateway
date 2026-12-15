"""Stdio MCPs default to no network (Task 8); network tiers (T24a).

A stdio entry launches with ``--network none`` unless it explicitly opts
into a tier: the gateway network (pre-T24a literal, backward compatible) or
the isolated egress tier (``network: egress``). Legacy launch snapshots
naming ``bridge``/``host``/custom networks are clamped to ``none`` at argv
construction and can never widen into a different tier. HTTP entries keep
joining the gateway network. ``docker_default_network`` was removed: it had
no consumer, and a stored row for it is ignored on load.
"""

from __future__ import annotations

import pytest

from mcp_gateway.config import Settings, settings, validate_config_snapshot
from mcp_gateway.config_registry import CONFIG_SPECS, STATIC_DEFAULTS
from mcp_gateway.mcps.catalog import CATALOG, entry_config, get_catalog
from mcp_gateway.mcps.runtime import ContainerConfig, DockerContainerRuntime

# Shipped stdio entries with no outbound needs: stay on no network.
LOCAL_STDIO_KEYS = ("everything", "memory", "sequential-thinking", "time")

# Shipped stdio entries that need outbound connections (internet or an
# operator-configured endpoint) but no app peering, re-tiered onto the
# isolated egress tier in T24a (they previously named the gateway network).
# T24b splits them: fixed-HTTPS + PROVEN proxy-honoring clients (github,
# youtube-transcript) moved to the internal proxied tier (huggingface is
# a likely-only candidate, reverted to open in fix round 1);
# the rest stay on the open NAT egress tier (see test_egress_proxy.py).
OPEN_EGRESS_STDIO_KEYS = (
    "clickhouse",
    "dispatch",
    "duckduckgo",
    "fetch",
    "forgejo",
    "huggingface",
    "playwright",
    "s3",
    "searxng",
    "truenas",
)
PROXIED_STDIO_KEYS = ("github", "youtube-transcript")
EGRESS_STDIO_KEYS = (*OPEN_EGRESS_STDIO_KEYS, *PROXIED_STDIO_KEYS)


def _argv_networks(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]


def _run_network(cfg: ContainerConfig) -> list[str]:
    return _argv_networks(DockerContainerRuntime().run_argv(cfg, "mcp-gw-ws-test"))


# -- shipped catalog classification ------------------------------------------


def test_shipped_catalog_classification() -> None:
    assert set(CATALOG) == {
        *LOCAL_STDIO_KEYS,
        *EGRESS_STDIO_KEYS,
        "poznote",
    }
    for key in LOCAL_STDIO_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert not entry.is_http, key
        assert entry.network is None, key
        assert entry_config(entry, {}).network == "none", key
    for key in OPEN_EGRESS_STDIO_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert not entry.is_http, key
        assert entry.network == "egress", key
        assert entry_config(entry, {}).network == settings.mcp_egress_network, key
    for key in PROXIED_STDIO_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert not entry.is_http, key
        assert entry.network == "proxied", key
        assert entry_config(entry, {}).network == settings.mcp_proxied_network, key


def test_http_entry_keeps_gateway_network() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    assert entry.is_http
    cfg = entry_config(entry, {})
    assert cfg.network == settings.mcp_gateway_network
    argv = DockerContainerRuntime().start_argv(cfg, "mcp-gw-ws-poz")
    assert _argv_networks(argv) == [settings.mcp_gateway_network]


# -- launch argv --------------------------------------------------------------


@pytest.mark.parametrize("key", LOCAL_STDIO_KEYS)
def test_default_stdio_entry_launches_without_network(key: str) -> None:
    entry = get_catalog(key)
    assert entry is not None
    cfg = entry_config(entry, {})
    assert cfg.disable_network is False
    assert _run_network(cfg) == ["none"]


@pytest.mark.parametrize("key", OPEN_EGRESS_STDIO_KEYS)
def test_opted_in_stdio_entry_launches_on_egress_network(key: str) -> None:
    entry = get_catalog(key)
    assert entry is not None
    cfg = entry_config(entry, {})
    assert cfg.disable_network is False
    assert _run_network(cfg) == [settings.mcp_egress_network]


@pytest.mark.parametrize("key", PROXIED_STDIO_KEYS)
def test_proxied_stdio_entry_launches_on_proxied_network(key: str) -> None:
    entry = get_catalog(key)
    assert entry is not None
    cfg = entry_config(entry, {})
    assert cfg.disable_network is False
    assert _run_network(cfg) == [settings.mcp_proxied_network]


def test_container_config_default_network_is_none() -> None:
    assert ContainerConfig(image="example/mcp").network == "none"
    assert _run_network(ContainerConfig(image="example/mcp")) == ["none"]


@pytest.mark.parametrize(
    "network", ["bridge", "host", "default", "custom-net", "None", "mcp-egress"]
)
def test_legacy_stdio_snapshot_network_is_clamped(network: str) -> None:
    # A pre-Task-8 container_json snapshot (or any direct construction) naming
    # a non-gateway network must not restore egress for a stdio launch.
    cfg = ContainerConfig(image="example/mcp", network=network)
    assert _run_network(cfg) == ["none"]


def test_stdio_gateway_network_is_the_only_opt_in() -> None:
    # Backward compatible: a pre-T24a snapshot naming the gateway network
    # still launches on the gateway tier (it cannot become egress).
    cfg = ContainerConfig(image="example/mcp", network=settings.mcp_gateway_network)
    assert _run_network(cfg) == [settings.mcp_gateway_network]


def test_stdio_egress_tier_names_launch_on_egress_network() -> None:
    by_name = ContainerConfig(image="example/mcp", network=settings.mcp_egress_network)
    assert _run_network(by_name) == [settings.mcp_egress_network]
    by_keyword = ContainerConfig(image="example/mcp", network="egress")
    assert _run_network(by_keyword) == [settings.mcp_egress_network]


def test_disable_network_wins_over_gateway_opt_in() -> None:
    cfg = ContainerConfig(
        image="example/mcp",
        network=settings.mcp_gateway_network,
        disable_network=True,
    )
    assert _run_network(cfg) == ["none"]


# -- docker_default_network removal --------------------------------------------


def test_docker_default_network_setting_removed() -> None:
    assert "docker_default_network" not in Settings.model_fields
    assert "docker_default_network" not in STATIC_DEFAULTS
    assert "docker_default_network" not in CONFIG_SPECS


# -- gateway network name must not be a built-in --------------------------------


@pytest.mark.parametrize("network", ["bridge", "host", "none", "default", "Bridge"])
def test_gateway_network_rejects_builtin_names(network: str) -> None:
    with pytest.raises(ValueError, match="mcp_gateway_network"):
        validate_config_snapshot({"mcp_gateway_network": network})


def test_gateway_network_accepts_user_defined_name() -> None:
    validate_config_snapshot({"mcp_gateway_network": "mcp-gateway-net"})
    validate_config_snapshot({"mcp_gateway_network": "gw-custom-net"})
