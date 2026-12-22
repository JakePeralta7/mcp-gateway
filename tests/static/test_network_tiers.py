"""Network tiers for launched MCPs (T24a, Wave 3).

Pins the tier model end to end without Docker or a database:

- compose topology (app absent from the egress networks; socket-proxy on no
  tier network; the open egress network is a non-internal bridge),
- catalog enum validation (the egress tier is accepted at every write path
  sharing the validator; bogus literals are rejected; legacy literals still
  resolve to their pre-T24a tiers; http entries may not use egress),
- the per-entry tier table for all 17 shipped catalog entries,
- launch resolution per tier incl. the legacy-snapshot clamp (a stored
  ``container_json`` snapshot can never widen into a different tier), and
- the egress/gateway network-name guardrails in configuration validation.

Tier mapping (catalog ``network`` literal -> actual Docker network):
unset stdio / ``none`` -> ``none``; unset http / the configured gateway
network name -> gateway tier; ``egress`` / the configured egress network
name -> open egress tier; ``proxied`` / the configured proxied network
name -> proxied tier (T24b). See ``resolve_catalog_network`` in catalog.py
and test_egress_proxy.py for the proxy tier.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from mcp_gateway.api.schemas.catalog import CatalogEntryIn
from mcp_gateway.config import Settings, settings, validate_config_snapshot
from mcp_gateway.config_registry import CONFIG_SPECS, STATIC_DEFAULTS
from mcp_gateway.mcps.catalog import (
    CATALOG,
    CatalogEntryModel,
    McpCatalogEntry,
    egress_network_name,
    entry_config,
    gateway_network_name,
    get_catalog,
    proxied_network_name,
    resolve_catalog_network,
)
from mcp_gateway.mcps.catalog_store import CatalogError, validate_and_build
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    DockerContainerRuntime,
    HttpTarget,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

# Per-entry tier table (T24a inventory, split by T24b). Open egress tier
# (literal "egress", NAT): stdio entries that cannot be allowlisted or are
# not proven proxy-aware. Proxied tier (literal "proxied", internal): fixed
# HTTPS upstreams with PROVEN proxy-honoring clients (github,
# youtube-transcript; huggingface is a likely-only candidate reverted to
# open in T24b fix round 1). None tier: local-only stdio. Gateway tier: poznote,
# whose http transport the gateway app must dial by container name.
OPEN_EGRESS_TIER_KEYS = (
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
PROXIED_TIER_KEYS = ("github", "youtube-transcript")
EGRESS_TIER_KEYS = (*OPEN_EGRESS_TIER_KEYS, *PROXIED_TIER_KEYS)
NONE_TIER_KEYS = ("everything", "memory", "sequential-thinking", "time")
GATEWAY_TIER_KEYS = ("poznote",)


def _payload(**overrides: object) -> dict:
    payload: dict = {"key": "tier-test", "name": "Tier Test", "image": "example/test:latest"}
    payload.update(overrides)
    return payload


def _argv_networks(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]


def _compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))


def _service_networks(compose: dict, service: str) -> set[str]:
    raw = compose["services"][service].get("networks")
    if raw is None:
        # No networks key: the service is on the implicit default network.
        return {"default"}
    if isinstance(raw, dict):
        return set(raw)
    return set(raw)


# -- compose topology --------------------------------------------------------


def test_compose_defines_egress_tier_network_as_open_bridge() -> None:
    networks = _compose()["networks"]
    assert "mcp-egress-net" in networks
    egress = networks["mcp-egress-net"]
    assert egress["name"] == "mcp-egress-net" == egress_network_name()
    assert egress.get("driver") == "bridge"
    # T24a/T24b: the open egress tier keeps NAT (proxied tier internalizes
    # on its own network; see test_egress_proxy.py).
    assert egress.get("internal") is False
    assert "mcp-gateway-net" in networks
    assert networks["mcp-gateway-net"]["name"] == gateway_network_name()


def test_app_is_not_attached_to_egress_network() -> None:
    compose = _compose()
    # docker-api is the Docker API seam (app + socket-proxy only), not an
    # egress tier; the app stays off both egress networks.
    assert _service_networks(compose, "app") == {"default", "mcp-gateway-net", "docker-api"}


def test_no_compose_service_attaches_to_egress_network() -> None:
    # By design: the app must not be attached, and neither may any other
    # compose service. Compose therefore does not create this network; the
    # gateway runtime creates it on demand at the first egress launch
    # (ensure_network in the stdio connection path). Pin both halves.
    compose = _compose()
    for service in compose["services"]:
        assert "mcp-egress-net" not in _service_networks(compose, service), service


def test_socket_proxy_is_on_no_tier_network() -> None:
    compose = _compose()
    # Only the internal docker-api seam (shared with the app): spawned MCPs on
    # any tier -- and db/clickhouse/egress-proxy -- must not be able to reach
    # the Docker daemon proxy.
    assert _service_networks(compose, "socket-proxy") == {"docker-api"}


def test_existing_service_network_memberships_unchanged() -> None:
    compose = _compose()
    # No tracing backend is bundled: OTLP backends are operator-provided, so
    # Jaeger must not reappear as a compose service (and tier peer) by accident.
    assert "jaeger" not in compose["services"]
    # db / clickhouse carry no networks key (implicit default only) and stay
    # off every MCP tier network.
    for service in ("db", "clickhouse"):
        assert compose["services"][service].get("networks") is None


# -- per-entry tier table ----------------------------------------------------


def test_per_entry_tier_table_is_pinned() -> None:
    assert set(CATALOG) == {*EGRESS_TIER_KEYS, *NONE_TIER_KEYS, *GATEWAY_TIER_KEYS}
    for key in OPEN_EGRESS_TIER_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert not entry.is_http, key
        assert entry.network == "egress", key
        assert entry_config(entry, {}).network == egress_network_name(), key
    for key in PROXIED_TIER_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert not entry.is_http, key
        assert entry.network == "proxied", key
        assert entry_config(entry, {}).network == proxied_network_name(), key
    for key in NONE_TIER_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert entry.network is None, key
        assert entry_config(entry, {}).network == "none", key
    for key in GATEWAY_TIER_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert entry.is_http, key
        # Unset network on an http entry resolves to the gateway tier (the
        # app must be able to dial the container by name; see poznote.yaml).
        assert entry.network is None, key
        assert entry_config(entry, {}).network == gateway_network_name(), key


# -- catalog enum validation ---------------------------------------------------


@pytest.mark.parametrize(
    "network",
    [
        None,
        "none",
        "egress",
        "mcp-egress-net",
        "proxied",
        "mcp-proxied-egress-net",
        "mcp-gateway-net",
    ],
)
def test_catalog_accepts_every_tier_literal(network: str | None) -> None:
    model = CatalogEntryModel.model_validate(_payload(network=network))
    assert model.network == network


@pytest.mark.parametrize(
    "network",
    ["host", "bridge", "default", "custom-net", "egress-net", "mcp-egress", "gateway"],
)
def test_catalog_rejects_bogus_network_literals(network: str) -> None:
    with pytest.raises(ValidationError, match="network"):
        CatalogEntryModel.model_validate(_payload(network=network))


_WRITE_PATHS = {
    "catalog_model": (CatalogEntryModel.model_validate, ValidationError),
    "admin_api_schema": (CatalogEntryIn.model_validate, ValidationError),
    "catalog_store": (validate_and_build, CatalogError),
}


def test_every_catalog_write_path_accepts_egress_and_rejects_bogus() -> None:
    # One validator backs the model, the admin schema and the store: pin the
    # same contract at each entry point instead of one copy per path.
    for write_path, (validate, error) in _WRITE_PATHS.items():
        assert validate(_payload(network="egress")).network == "egress", write_path
        try:
            validate(_payload(network="arbitrary-net"))
        except error as exc:
            assert "network" in str(exc), f"{write_path}: {exc}"
        else:
            pytest.fail(f"{write_path} accepted bogus network 'arbitrary-net'")


@pytest.mark.parametrize(
    "network", ["egress", "mcp-egress-net", "proxied", "mcp-proxied-egress-net"]
)
def test_http_entry_may_not_use_egress_tier_on_any_write_path(network: str) -> None:
    payload = _payload(transport="http", container_port=8045, network=network)
    with pytest.raises(ValidationError, match="egress"):
        CatalogEntryModel.model_validate(payload)
    with pytest.raises(ValidationError, match="egress"):
        CatalogEntryIn.model_validate({**payload, "key": "tier-test"})
    with pytest.raises(CatalogError, match="egress"):
        validate_and_build(payload)


def test_http_egress_is_rejected_at_resolution_too() -> None:
    # A hand-built dataclass bypasses the pydantic validator; entry_config
    # must still refuse to strand (or widen) an http entry onto egress.
    entry = McpCatalogEntry(
        key="tier-test",
        name="Tier Test",
        description="hand-built",
        image="example/test:latest",
        transport="http",
        container_port=8045,
        network="egress",
    )
    with pytest.raises(ValueError, match="egress"):
        entry_config(entry, {})


def test_catalog_egress_keyword_survives_network_renames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_gateway_network", "gw-custom-net")
    monkeypatch.setattr(settings, "mcp_egress_network", "eg-custom-net")
    monkeypatch.setattr(settings, "mcp_proxied_network", "px-custom-net")
    # The keywords are rename-proof, like "none".
    assert CatalogEntryModel.model_validate(_payload(network="egress")).network == "egress"
    assert CatalogEntryModel.model_validate(_payload(network="proxied")).network == "proxied"
    assert resolve_catalog_network("egress", is_http=False) == "eg-custom-net"
    assert resolve_catalog_network("proxied", is_http=False) == "px-custom-net"
    assert (
        CatalogEntryModel.model_validate(_payload(network="eg-custom-net")).network
        == "eg-custom-net"
    )
    with pytest.raises(ValidationError, match="network"):
        CatalogEntryModel.model_validate(_payload(network="mcp-egress-net"))


# -- catalog literal -> tier resolution (backward compatibility) -------------


@pytest.mark.parametrize(
    ("network", "is_http", "expected"),
    [
        (None, False, "none"),
        ("none", False, "none"),
        ("mcp-gateway-net", False, "mcp-gateway-net"),
        ("egress", False, "mcp-egress-net"),
        ("mcp-egress-net", False, "mcp-egress-net"),
        ("proxied", False, "mcp-proxied-egress-net"),
        ("mcp-proxied-egress-net", False, "mcp-proxied-egress-net"),
        (None, True, "mcp-gateway-net"),
        ("none", True, "none"),
        ("mcp-gateway-net", True, "mcp-gateway-net"),
    ],
)
def test_resolve_catalog_network_mapping(network: str | None, is_http: bool, expected: str) -> None:
    assert resolve_catalog_network(network, is_http=is_http) == expected


def test_legacy_literals_resolve_exactly_as_before_renames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_gateway_network", "gw-custom-net")
    monkeypatch.setattr(settings, "mcp_egress_network", "eg-custom-net")
    assert resolve_catalog_network("gw-custom-net", is_http=False) == "gw-custom-net"
    assert resolve_catalog_network(None, is_http=False) == "none"
    assert resolve_catalog_network(None, is_http=True) == "gw-custom-net"


# -- launch resolution per tier (exactly one network) ------------------------


@pytest.mark.parametrize(
    ("snapshot_network", "expected"),
    [
        ("mcp-gateway-net", "mcp-gateway-net"),
        ("mcp-egress-net", "mcp-egress-net"),
        ("egress", "mcp-egress-net"),
        ("mcp-proxied-egress-net", "mcp-proxied-egress-net"),
        ("proxied", "mcp-proxied-egress-net"),
        ("none", "none"),
    ],
)
def test_stdio_snapshot_launches_on_its_own_tier_only(snapshot_network: str, expected: str) -> None:
    cfg = ContainerConfig(image="example/mcp", network=snapshot_network)
    argv = DockerContainerRuntime().run_argv(cfg, "mcp-gw-ws-test")
    assert _argv_networks(argv) == [expected]


@pytest.mark.parametrize(
    "network", ["bridge", "host", "default", "custom-net", "mcp-egress", "None"]
)
def test_stdio_legacy_snapshot_cannot_widen_to_any_tier(network: str) -> None:
    cfg = ContainerConfig(image="example/mcp", network=network)
    argv = DockerContainerRuntime().run_argv(cfg, "mcp-gw-ws-test")
    assert _argv_networks(argv) == ["none"]


@pytest.mark.parametrize(
    "network", ["mcp-gateway-net", "mcp-egress-net", "egress", "proxied", "mcp-proxied-egress-net"]
)
def test_disable_network_wins_over_every_tier(network: str) -> None:
    cfg = ContainerConfig(image="example/mcp", network=network, disable_network=True)
    argv = DockerContainerRuntime().run_argv(cfg, "mcp-gw-ws-test")
    assert _argv_networks(argv) == ["none"]


def _http_cfg(network: str) -> ContainerConfig:
    return ContainerConfig(
        image="example/mcp",
        network=network,
        http=HttpTarget(container_port=8045, path="/mcp", publish=True),
    )


@pytest.mark.parametrize(
    ("snapshot_network", "expected"),
    [
        ("mcp-gateway-net", "mcp-gateway-net"),
        ("none", "none"),
        # Fail safe to none: never widen an egress/legacy http snapshot onto
        # the gateway tier, and never launch it where the app cannot go.
        ("mcp-egress-net", "none"),
        ("egress", "none"),
        ("mcp-proxied-egress-net", "none"),
        ("proxied", "none"),
        ("bridge", "none"),
        ("host", "none"),
    ],
)
def test_http_snapshot_clamp(snapshot_network: str, expected: str) -> None:
    argv = DockerContainerRuntime().start_argv(_http_cfg(snapshot_network), "mcp-gw-ws-test")
    assert _argv_networks(argv) == [expected]


def test_every_shipped_entry_launches_with_exactly_one_network() -> None:
    runtime = DockerContainerRuntime()
    for key, entry in sorted(CATALOG.items()):
        cfg = entry_config(entry, {})
        argv = (
            runtime.start_argv(cfg, "mcp-gw-ws-test")
            if entry.is_http
            else runtime.run_argv(cfg, "mcp-gw-ws-test")
        )
        networks = _argv_networks(argv)
        assert len(networks) == 1, (key, networks)


def test_single_network_assertion_rejects_zero_or_two_attachments() -> None:
    runtime = DockerContainerRuntime()
    runtime._assert_single_network(["docker", "run", "--network", "none", "img"])
    with pytest.raises(ValueError, match="exactly one"):
        runtime._assert_single_network(["docker", "run", "img"])
    with pytest.raises(ValueError, match="exactly one"):
        runtime._assert_single_network(["docker", "run", "--network", "a", "--network", "b", "img"])


# -- network-name configuration guardrails -----------------------------------


def test_egress_network_setting_defaults_are_locked_together() -> None:
    assert Settings(_env_file=None).mcp_egress_network == "mcp-egress-net"
    assert settings.mcp_egress_network == "mcp-egress-net"
    assert STATIC_DEFAULTS["mcp_egress_network"] == "mcp-egress-net"
    assert CONFIG_SPECS["mcp_egress_network"].default == "mcp-egress-net"
    # Deployment wiring, hidden in the Settings UI like the gateway network.
    assert CONFIG_SPECS["mcp_egress_network"].ui_hidden is True


TIER_NETWORK_SETTINGS = ("mcp_gateway_network", "mcp_egress_network", "mcp_proxied_network")


@pytest.mark.parametrize("setting", TIER_NETWORK_SETTINGS)
def test_tier_networks_reject_builtin_names(setting: str) -> None:
    # One validator backs every tier network setting, in both the config
    # snapshot and the Settings model: exercise each setting name against
    # the builtin set (including the case-folding "Bridge" entry).
    for network in ("bridge", "host", "none", "default", "Bridge"):
        with pytest.raises(ValueError, match=setting):
            validate_config_snapshot({setting: network})
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{setting: network})


def test_egress_network_must_differ_from_gateway_network() -> None:
    with pytest.raises(ValueError, match="mcp_egress_network"):
        validate_config_snapshot(
            {"mcp_gateway_network": "tier-net", "mcp_egress_network": "tier-net"}
        )


def test_gateway_network_must_not_be_the_egress_keyword() -> None:
    with pytest.raises(ValueError, match="mcp_gateway_network"):
        validate_config_snapshot({"mcp_gateway_network": "egress"})


def test_custom_tier_network_names_are_accepted() -> None:
    validate_config_snapshot(
        {"mcp_gateway_network": "gw-custom-net", "mcp_egress_network": "eg-custom-net"}
    )
