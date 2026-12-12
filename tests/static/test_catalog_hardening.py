"""Catalog network allowlist and env-interpolation scrub (Task 4).

The network rule lives on ``CatalogEntryModel``, the shared validator for
shipped YAML loading, the admin API schema (``CatalogEntryIn`` subclass),
``catalog_store.validate_and_build`` (DB CRUD), and DB row reload
(``entry_from_row``) - so each entry point is exercised here directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mcp_gateway.api.schemas.catalog import CatalogEntryIn
from mcp_gateway.config import settings
from mcp_gateway.mcps.catalog import CatalogEntryModel, load_catalog
from mcp_gateway.mcps.catalog_store import CatalogError, validate_and_build
from mcp_gateway.mcps.diagnostics import resolve_env
from mcp_gateway.mcps.runtime import ContainerConfig, DockerContainerRuntime, HttpTarget


def _payload(**overrides: object) -> dict:
    payload: dict = {"key": "net-test", "name": "Net Test", "image": "example/test:latest"}
    payload.update(overrides)
    return payload


# -- network allowlist ----------------------------------------------------


@pytest.mark.parametrize("network", [None, "none"])
def test_catalog_allows_unset_and_none_network(network: str | None) -> None:
    model = CatalogEntryModel.model_validate(_payload(network=network))
    assert model.network == network


def test_catalog_allows_configured_gateway_network() -> None:
    model = CatalogEntryModel.model_validate(
        _payload(network=settings.mcp_gateway_network)
    )
    assert model.network == settings.mcp_gateway_network


def test_catalog_gateway_network_name_is_the_configured_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_gateway_network", "gw-custom-net")
    assert (
        CatalogEntryModel.model_validate(_payload(network="gw-custom-net")).network
        == "gw-custom-net"
    )
    # The previous configured name is no longer the gateway network.
    with pytest.raises(ValidationError, match="network"):
        CatalogEntryModel.model_validate(_payload(network="mcp-gateway-net"))


@pytest.mark.parametrize(
    "network",
    ["host", "bridge", "default", "custom-net", "socket-proxy-net"],
)
def test_catalog_rejects_disallowed_networks(network: str) -> None:
    with pytest.raises(ValidationError, match="network"):
        CatalogEntryModel.model_validate(_payload(network=network))


@pytest.mark.parametrize("network", ["host", "arbitrary-net"])
def test_catalog_store_validator_rejects_disallowed_network(network: str) -> None:
    # DB CRUD path: validate_and_build shares CatalogEntryModel.
    with pytest.raises(CatalogError, match="network"):
        validate_and_build(_payload(network=network))


@pytest.mark.parametrize("network", ["host", "bridge"])
def test_admin_api_schema_rejects_disallowed_network(network: str) -> None:
    with pytest.raises(ValidationError, match="network"):
        CatalogEntryIn.model_validate(_payload(network=network))


def test_shipped_yaml_with_host_network_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "badnet.yaml").write_text(
        "key: badnet\n"
        "name: Bad Net\n"
        "image: example/bad:latest\n"
        "network: host\n",
        encoding="utf-8",
    )
    (tmp_path / "goodnet.yaml").write_text(
        "key: goodnet\n"
        "name: Good Net\n"
        "image: example/good:latest\n"
        "network: none\n",
        encoding="utf-8",
    )
    catalog = load_catalog(tmp_path)
    assert set(catalog) == {"goodnet"}
    assert catalog["goodnet"].network == "none"


# -- env interpolation scrub -----------------------------------------------


def test_resolve_env_cannot_read_process_sentinel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GW_SENTINEL_SECRET", "planted-in-process")
    resolved = resolve_env({"B": "${GW_SENTINEL_SECRET}"})
    assert resolved == {"B": "${GW_SENTINEL_SECRET}"}
    assert "planted-in-process" not in resolved.values()


def test_resolve_env_cycle_terminates() -> None:
    resolved = resolve_env({"A": "${B}", "B": "${A}"})
    assert resolved["A"].startswith("${")
    assert resolved["B"].startswith("${")


def test_docker_argv_cannot_leak_process_sentinel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GW_SENTINEL_SECRET", "planted-in-process")
    monkeypatch.setattr(settings, "mcp_env_delivery", "argv")
    cfg = ContainerConfig(
        image="example/test:latest",
        env={"OWN": "mine", "LEAK": "${GW_SENTINEL_SECRET}", "DERIVED": "${OWN}/x"},
        network=settings.mcp_gateway_network,
        http=HttpTarget(container_port=8045, path="/mcp", publish=True),
    )
    argv = DockerContainerRuntime().start_argv(cfg, "mcp-gw-ws-test")
    assert "planted-in-process" not in argv
    assert "LEAK=${GW_SENTINEL_SECRET}" in argv
    assert "DERIVED=mine/x" in argv
