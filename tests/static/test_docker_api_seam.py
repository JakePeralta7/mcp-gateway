"""Docker API seam: socket-proxy reachability and the replacement contract.

The gateway never holds the raw Docker socket: ``socket-proxy`` does, and the
app reaches it at ``tcp://socket-proxy:2375``. That alias + port is the stable
contract a replacement must honor (see
``docs/content/operations/docker-api-proxy.md``). These tests pin the network
topology that keeps the seam narrow: the proxy and the app share exactly one
dedicated internal network, and nothing else can reach it.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))


def _service_networks(compose: dict, service: str) -> list[str]:
    raw = compose["services"][service].get("networks")
    if raw is None:
        # No networks key: the service is on the implicit default network.
        return ["default"]
    if isinstance(raw, dict):
        return list(raw)
    return list(raw)


def test_socket_proxy_is_isolated_on_the_docker_api_network() -> None:
    compose = _compose()
    # Exactly one network: no default, no tier network, no gateway network.
    assert _service_networks(compose, "socket-proxy") == ["docker-api"]
    # Internal: no NAT / outside route. The proxy only listens (the daemon is
    # reached over the mounted unix socket) and the app dials it by DNS name.
    docker_api = compose["networks"]["docker-api"]
    assert docker_api.get("internal") is True
    assert docker_api.get("driver") == "bridge"


def test_app_is_the_only_docker_api_client() -> None:
    compose = _compose()
    app = compose["services"]["app"]
    assert "docker-api" in _service_networks(compose, "app")
    # The alias + port is the replacement contract; keep it byte-identical.
    assert app["environment"]["DOCKER_HOST"] == "tcp://socket-proxy:2375"
    # Only the app and the proxy are attached to the seam.
    attached = {
        service
        for service in compose["services"]
        if "docker-api" in _service_networks(compose, service)
    }
    assert attached == {"app", "socket-proxy"}


def test_other_services_cannot_reach_the_docker_api() -> None:
    compose = _compose()
    for service in ("db", "clickhouse", "egress-proxy"):
        assert "docker-api" not in _service_networks(compose, service), service
