"""Egress proxy + internalized proxied tier (T24b, Wave 3).

Pins the T24b split without Docker or a database:

- compose topology: the egress-proxy (Squid) service is hardened, has no
  published ports, attaches exactly to default + the internal proxied
  network; the app stays off both egress networks; the open egress
  network keeps NAT while the proxied network is internal,
- Squid allowlist config structure: CONNECT to port 443 only, the exact
  allowlisted destinations, default-deny last, no TLS interception, no
  disk cache, no conf.d include (the Ubuntu localnet allow must not leak),
- proxy env injection at launch: forced on the proxied tier only,
  operator-set proxy vars overridden with a warning, NO_PROXY loopback
  merged, gateway/none/open/http launches untouched,
- runtime ensure-network: the proxied network is created --internal (the
  Docker API default is internal=false) while other tier networks are
  created plain,
- the per-entry migration table (github/youtube-transcript proxied --
  proven cooperation only; huggingface reverted to open in fix round 1,
  a likely-only candidate; the other T24a egress entries stay open,
  reasoned in their YAML comments), and
- the mcp_proxied_network config guardrails mirroring T24a's egress ones.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
import yaml

from mcp_gateway.config import Settings, settings, validate_config_snapshot
from mcp_gateway.config_registry import CONFIG_SPECS, STATIC_DEFAULTS
from mcp_gateway.mcps.catalog import (
    CATALOG,
    PROXY_ENV_VARS,
    apply_egress_proxy_env,
    entry_config,
    get_catalog,
    proxied_network_name,
)
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import (
    EGRESS_PROXY_SERVICE,
    EGRESS_PROXY_URL,
    ContainerConfig,
    DockerContainerRuntime,
    HttpTarget,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SQUID_CONF = REPO_ROOT / "docker" / "egress-proxy" / "squid.conf"

PROXIED_KEYS = ("github", "youtube-transcript")
OPEN_KEYS = (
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

# Destinations the T24b inventory proves for the proxied tier (all HTTPS 443).
EXPECTED_ALLOWLIST_DOMAINS = {
    "api.github.com",
    "youtube.com",
    "www.youtube.com",
}


def _compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))


def _service_networks(compose: dict, service: str) -> set[str]:
    raw = compose["services"][service].get("networks")
    if raw is None:
        return {"default"}
    if isinstance(raw, dict):
        return set(raw)
    return set(raw)


def _squid_directives() -> list[str]:
    """Non-comment, non-blank squid.conf lines (the effective config)."""
    lines = []
    for raw in SQUID_CONF.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return lines


# -- compose: proxy service ---------------------------------------------------


def test_egress_proxy_service_is_hardened_and_unpublished() -> None:
    proxy = _compose()["services"]["egress-proxy"]
    # Digest-pinned image (tag@sha256:<64 hex>), never a floating tag alone.
    assert re.fullmatch(r"ubuntu/squid:[^@\s]+@sha256:[0-9a-f]{64}", proxy["image"])
    # Non-root proxy user (uid/gid verified against the image /etc/passwd).
    assert proxy["user"] == "13:13"
    assert proxy["read_only"] is True
    assert proxy["cap_drop"] == ["ALL"]
    assert any("no-new-privileges" in str(opt) for opt in proxy["security_opt"])
    # No published ports: reachable only from its networks by DNS name.
    assert "ports" not in proxy
    # Log rotation on the json-file driver.
    assert proxy["logging"]["driver"] == "json-file"
    assert proxy["logging"]["options"] == {"max-size": "10m", "max-file": "3"}
    # Config mounted read-only; tmpfs only where squid needs writable paths.
    volumes = {str(v) for v in proxy["volumes"]}
    assert "./docker/egress-proxy/squid.conf:/etc/squid/squid.conf:ro" in volumes
    tmpfs_targets = {str(t).split(":", 1)[0] for t in proxy["tmpfs"]}
    assert tmpfs_targets == {"/tmp", "/var/log/squid"}


def test_egress_proxy_network_attachments_are_exact() -> None:
    compose = _compose()
    # Proxy itself: default (its NAT/DNS egress) + proxied network only.
    assert _service_networks(compose, "egress-proxy") == {"default", "mcp-proxied-egress-net"}
    # App off both egress networks (docker-api is the Docker API seam, not an
    # egress tier); socket-proxy on no tier network.
    assert _service_networks(compose, "app") == {"default", "mcp-gateway-net", "docker-api"}
    assert _service_networks(compose, "socket-proxy") == {"docker-api"}
    # The proxy is the ONLY compose service on the proxied network, and no
    # service attaches to the open egress network via the proxy.
    for service in compose["services"]:
        if service == "egress-proxy":
            continue
        assert "mcp-proxied-egress-net" not in _service_networks(compose, service), service
        assert "mcp-egress-net" not in _service_networks(compose, service), service


def test_compose_tier_network_internal_flags() -> None:
    networks = _compose()["networks"]
    proxied = networks["mcp-proxied-egress-net"]
    assert proxied["name"] == "mcp-proxied-egress-net" == proxied_network_name()
    assert proxied.get("driver") == "bridge"
    assert proxied.get("internal") is True
    # Open tier unchanged from T24a: NAT bridge, app not attached.
    assert networks["mcp-egress-net"].get("internal") is False


# -- squid.conf structure -------------------------------------------------------


def test_squid_conf_is_connect_443_only_default_deny() -> None:
    directives = _squid_directives()
    assert directives.count("http_port 3128") == 1
    # Port policy: 443 only (no plain-HTTP/LAN exceptions in the inventory).
    assert "acl SSL_ports port 443" in directives
    assert "acl Safe_ports port 443" in directives
    acl_ports = {
        int(m.group(1))
        for d in directives
        if d.startswith("acl ")
        for m in [re.search(r"\bport\s+(\d+)", d)]
        if m
    }
    assert acl_ports == {443}
    # CONNECT method gate before the allow.
    assert "acl CONNECT method CONNECT" in directives
    assert "http_access deny !Safe_ports" in directives
    assert "http_access deny CONNECT !SSL_ports" in directives
    # Order: port denies precede the CONNECT allow; default-deny is last.
    access = [d for d in directives if d.startswith("http_access")]
    assert access[-1] == "http_access deny all"
    assert "http_access allow CONNECT allowed_destinations" in access
    assert access.index("http_access deny !Safe_ports") < access.index(
        "http_access allow CONNECT allowed_destinations"
    )


def test_squid_conf_allowlist_matches_inventory_exactly() -> None:
    domains: set[str] = set()
    for line in _squid_directives():
        if line.startswith("acl allowed_destinations dstdomain"):
            domains.update(line.split()[3:])
    assert domains == EXPECTED_ALLOWLIST_DOMAINS


def test_squid_conf_never_intercepts_and_never_caches() -> None:
    directives = _squid_directives()
    joined = "\n".join(directives)
    # CONNECT tunneling only: no TLS interception directives.
    assert "ssl_bump" not in joined
    assert "https_port" not in joined
    # No disk cache (read-only rootfs); pid/coredump on /tmp tmpfs.
    assert not any(d.startswith("cache_dir") for d in directives)
    assert "cache deny all" in directives
    assert "pid_filename /tmp/squid.pid" in directives
    # Logs go to the files the image entrypoint tails onto container stdout.
    assert "access_log stdio:/var/log/squid/access.log squid" in directives
    # The Ubuntu package conf.d (http_access allow localnet) must not leak in.
    assert not any("include" in d for d in directives)


# -- per-entry migration table ----------------------------------------------------


def test_migration_table_proxied_vs_open() -> None:
    for key in PROXIED_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert entry.network == "proxied", key
        assert entry_config(entry, {}).network == proxied_network_name(), key
    for key in OPEN_KEYS:
        entry = get_catalog(key)
        assert entry is not None, key
        assert entry.network == "egress", key
        assert entry_config(entry, {}).network == settings.mcp_egress_network, key
    assert set(CATALOG) == {
        *PROXIED_KEYS,
        *OPEN_KEYS,
        "everything",
        "memory",
        "sequential-thinking",
        "time",
        "poznote",
    }


# -- proxy env injection ----------------------------------------------------------


def _proxied_cfg(env: dict[str, str] | None = None) -> ContainerConfig:
    return ContainerConfig(image="example/mcp", network=proxied_network_name(), env=dict(env or {}))


def test_proxied_tier_gets_proxy_env() -> None:
    cfg = apply_egress_proxy_env(_proxied_cfg({"FOO": "bar"}))
    assert cfg.env["FOO"] == "bar"
    for key in PROXY_ENV_VARS:
        assert cfg.env[key] == EGRESS_PROXY_URL, key
    assert cfg.env["NO_PROXY"] == "localhost,127.0.0.1,::1"
    assert cfg.env["no_proxy"] == "localhost,127.0.0.1,::1"
    # The injected URL names the compose service on its listening port.
    assert EGRESS_PROXY_URL == f"http://{EGRESS_PROXY_SERVICE}:3128"


def test_proxied_tier_keyword_also_gets_proxy_env() -> None:
    cfg = ContainerConfig(image="example/mcp", network="proxied", env={})
    assert apply_egress_proxy_env(cfg).env["HTTP_PROXY"] == EGRESS_PROXY_URL


def test_operator_proxy_override_is_ignored_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = _proxied_cfg({"HTTP_PROXY": "http://operator-proxy:9999", "https_proxy": "http://x:1"})
    with caplog.at_level(logging.WARNING):
        out = apply_egress_proxy_env(cfg)
    assert out.env["HTTP_PROXY"] == EGRESS_PROXY_URL
    assert out.env["https_proxy"] == EGRESS_PROXY_URL
    assert "ignoring operator-set HTTP_PROXY" in caplog.text


def test_no_proxy_merges_operator_loopback_entries() -> None:
    cfg = _proxied_cfg({"NO_PROXY": "example.internal,localhost"})
    out = apply_egress_proxy_env(cfg)
    entries = out.env["NO_PROXY"].split(",")
    assert entries[0] == "localhost"
    assert "example.internal" in entries
    assert entries.count("localhost") == 1


@pytest.mark.parametrize(
    "cfg",
    [
        ContainerConfig(image="example/mcp", network="mcp-gateway-net", env={}),
        ContainerConfig(image="example/mcp", network="none", env={}),
        ContainerConfig(image="example/mcp", network="mcp-egress-net", env={}),
        ContainerConfig(image="example/mcp", network="egress", env={}),
        ContainerConfig(
            image="example/mcp",
            network="mcp-proxied-egress-net",
            env={},
            disable_network=True,
        ),
        ContainerConfig(
            image="example/mcp",
            network="mcp-proxied-egress-net",
            env={},
            http=HttpTarget(container_port=8045, path="/mcp", publish=True),
        ),
    ],
)
def test_non_proxied_tiers_get_no_proxy_injection(cfg: ContainerConfig) -> None:
    out = apply_egress_proxy_env(cfg)
    assert out is cfg
    assert "HTTP_PROXY" not in out.env


def test_manager_launch_path_injects_proxy_env() -> None:
    # The manager applies injection in _launch_config (via _with_egress_proxy),
    # shared by catalog-resolved and snapshot-fallback specs.
    class _StubRuntime:
        pass

    manager = McpManager(runtime=_StubRuntime())  # type: ignore[arg-type]
    entry = get_catalog("github")
    assert entry is not None
    cfg = manager._with_egress_proxy(entry_config(entry, {"HTTP_PROXY": "http://op:1"}))
    assert cfg.env["HTTPS_PROXY"] == EGRESS_PROXY_URL
    # Gateway-tier entry (poznote http): untouched.
    poz = get_catalog("poznote")
    assert poz is not None
    assert "HTTP_PROXY" not in manager._with_egress_proxy(entry_config(poz, {})).env


def test_every_shipped_proxied_entry_gets_proxy_env_and_others_do_not() -> None:
    for key, entry in CATALOG.items():
        cfg = entry_config(entry, {})
        out = apply_egress_proxy_env(cfg)
        has_proxy = "HTTP_PROXY" in out.env
        assert has_proxy is (key in PROXIED_KEYS), key
        if key in PROXIED_KEYS:
            assert out.env["http_proxy"] == EGRESS_PROXY_URL, key


# -- runtime-created proxied network is internal ----------------------------------


async def test_ensure_network_creates_proxied_network_internal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = DockerContainerRuntime()
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str]:
        calls.append(args)
        # inspect fails (missing) -> create path; everything else succeeds.
        return (1, "missing") if args[:2] == ("network", "inspect") else (0, "")

    monkeypatch.setattr(runtime, "_run", fake_run)
    await runtime.ensure_network(proxied_network_name())
    assert ("network", "create", "--internal", proxied_network_name()) in calls
    # The tier keyword resolves to the configured name before creation.
    calls.clear()
    await runtime.ensure_network("proxied")
    assert ("network", "create", "--internal", proxied_network_name()) in calls


@pytest.mark.parametrize("name", ["mcp-egress-net", "mcp-gateway-net", "custom-net"])
async def test_ensure_network_creates_other_networks_without_internal(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    runtime = DockerContainerRuntime()
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str]:
        calls.append(args)
        return (1, "missing") if args[:2] == ("network", "inspect") else (0, "")

    monkeypatch.setattr(runtime, "_run", fake_run)
    await runtime.ensure_network(name)
    assert ("network", "create", name) in calls
    assert not any("--internal" in c for c in calls)


async def test_ensure_network_existing_network_is_not_recreated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = DockerContainerRuntime()
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args: str) -> tuple[int, str]:
        calls.append(args)
        return (0, "{}")

    monkeypatch.setattr(runtime, "_run", fake_run)
    await runtime.ensure_network(proxied_network_name())
    assert calls == [("network", "inspect", proxied_network_name())]


# -- mcp_proxied_network guardrails -------------------------------------------------


def test_proxied_network_setting_defaults_are_locked_together() -> None:
    assert Settings(_env_file=None).mcp_proxied_network == "mcp-proxied-egress-net"
    assert settings.mcp_proxied_network == "mcp-proxied-egress-net"
    assert STATIC_DEFAULTS["mcp_proxied_network"] == "mcp-proxied-egress-net"
    assert CONFIG_SPECS["mcp_proxied_network"].default == "mcp-proxied-egress-net"
    assert CONFIG_SPECS["mcp_proxied_network"].ui_hidden is True


def test_proxied_network_must_differ_from_gateway_and_egress() -> None:
    with pytest.raises(ValueError, match="mcp_proxied_network"):
        validate_config_snapshot({"mcp_proxied_network": "mcp-gateway-net"})
    with pytest.raises(ValueError, match="mcp_proxied_network"):
        validate_config_snapshot({"mcp_proxied_network": "mcp-egress-net"})
    # The other tier names must not squat on the proxied keyword either.
    with pytest.raises(ValueError, match="mcp_gateway_network"):
        validate_config_snapshot({"mcp_gateway_network": "proxied"})
    with pytest.raises(ValueError, match="mcp_egress_network"):
        validate_config_snapshot({"mcp_egress_network": "proxied"})
    # The proxied setting itself rejects both tier keywords.
    with pytest.raises(ValueError, match="mcp_proxied_network"):
        validate_config_snapshot({"mcp_proxied_network": "egress"})
    with pytest.raises(ValueError, match="mcp_proxied_network"):
        validate_config_snapshot({"mcp_proxied_network": "proxied"})


def test_proxied_network_accepts_distinct_user_defined_names() -> None:
    validate_config_snapshot(
        {
            "mcp_gateway_network": "gw-custom-net",
            "mcp_egress_network": "eg-custom-net",
            "mcp_proxied_network": "px-custom-net",
        }
    )
