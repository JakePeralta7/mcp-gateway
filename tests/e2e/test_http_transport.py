"""Tests for http-transport MCPs: launch spec, endpoints, env headers, readiness."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from mcp_gateway.config import settings
from mcp_gateway.mcps.catalog import (
    CATALOG,
    entry_config,
    get_catalog,
    http_target,
    list_catalog,
    merge_env,
)
from mcp_gateway.mcps.diagnostics import (
    interpolate,
    missing_env_refs,
    resolve_env,
    resolve_headers,
)
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import (
    ContainerConfig,
    ContainerStartFailed,
    DockerContainerRuntime,
    HttpTarget,
    env_file_paths,
)

# -- env refs -------------------------------------------------------------


def test_interpolate_resolves_nested_refs() -> None:
    assert interpolate("${MCP_PORT}", {"MCP_PORT": "8045"}) == "8045"
    # Unknown refs stay literal so docker/shell can expand them itself.
    assert interpolate("${NOPE}", {}) == "${NOPE}"
    assert interpolate("plain", {}) == "plain"


def test_resolve_env_reports_missing_refs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRET_TOKEN", raising=False)
    env = {"A": "1", "B": "${SECRET_TOKEN}"}
    assert missing_env_refs(env) == ["SECRET_TOKEN"]
    assert resolve_env(env)["A"] == "1"


def test_resolve_env_uses_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "from-process")
    assert resolve_env({"B": "${SECRET_TOKEN}"})["B"] == "from-process"


# -- http headers ---------------------------------------------------------


def test_resolve_headers_interpolates() -> None:
    headers = resolve_headers({"Authorization": "Bearer ${TOK}"}, {"TOK": "s3cret"})
    assert headers == {"Authorization": "Bearer s3cret"}


def test_resolve_headers_drops_header_with_missing_var() -> None:
    # A half-resolved header would send "Bearer None" upstream.
    assert resolve_headers({"Authorization": "Bearer ${TOK}"}, {}) == {}


# -- catalog --------------------------------------------------------------


def test_poznote_entry_is_http() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    assert entry.transport == "http"
    assert entry.is_http
    assert entry.container_port == 8045
    assert entry.path == "/mcp"
    # Published on 127.0.0.1 only: reachable by a host-run gateway, not the network.
    assert entry.publish is True
    assert entry.network is None


def test_every_http_entry_has_a_port() -> None:
    for entry in CATALOG.values():
        if entry.is_http:
            assert entry.container_port is not None, entry.key


def test_stdlib_entries_stay_stdio() -> None:
    http_keys = {e.key for e in list_catalog() if e.is_http}
    # Sanity check the split so a typo in a yaml file is caught here.
    assert "poznote" in http_keys
    assert "memory" not in http_keys


def test_entry_config_wires_http_target_and_network() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    cfg = entry_config(entry, {})
    assert isinstance(cfg, ContainerConfig)
    assert cfg.http is not None
    assert cfg.http.container_port == 8045
    assert cfg.network == settings.mcp_gateway_network


def test_entry_config_for_stdio_has_no_http() -> None:
    entry = get_catalog("memory")
    assert entry is not None
    assert entry_config(entry, {}).http is None


def test_entry_config_merges_env() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    cfg = entry_config(entry, {"POZNOTE_API_URL": "https://notes.example.com/api/v1"})
    assert cfg.env["POZNOTE_API_URL"] == "https://notes.example.com/api/v1"


def test_merge_env_omits_unset_optional_vars() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    env = merge_env(entry, {})
    # Neither a default nor a value was supplied, so neither key is invented.
    assert "POZNOTE_API_URL" not in env
    assert "POZNOTE_MCP_AUTH_TOKEN" not in env


def test_merge_env_applies_declared_default() -> None:
    entry = get_catalog("forgejo")
    assert entry is not None
    env = merge_env(entry, {})
    assert env["FORGEJO_TIMEOUT"] == "30"


def test_merge_env_user_value_wins_over_default() -> None:
    entry = get_catalog("forgejo")
    assert entry is not None
    env = merge_env(entry, {"FORGEJO_TIMEOUT": "90"})
    assert env["FORGEJO_TIMEOUT"] == "90"


def test_http_target_rejects_missing_port() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    broken = type(entry)(**{**entry.__dict__, "container_port": None})
    with pytest.raises(ValueError, match="container_port"):
        http_target(broken)


# -- launch spec ----------------------------------------------------------


def _http_config(**overrides) -> ContainerConfig:
    base = {
        "image": "poznote-mcp",
        "tag": "6",
        "env": {"MCP_PORT": "8045"},
        "http": HttpTarget(container_port=8045, path="/mcp", publish=True),
        "network": settings.mcp_gateway_network,
    }
    base.update(overrides)
    return ContainerConfig(**base)


def test_start_argv_is_detached_and_publishes_port() -> None:
    runtime = DockerContainerRuntime()
    argv = runtime.start_argv(_http_config(), "mcp-gw-ws-poz")

    assert argv[0:2] == ["docker", "run"]
    assert "-d" in argv
    # Detached containers must not ask for an attached stdin pipe.
    assert "-i" not in argv
    assert "--rm" in argv
    assert "mcp-gw-ws-poz" in argv
    port_args = [argv[i + 1] for i, a in enumerate(argv) if a == "-p"]
    assert port_args == ["127.0.0.1::8045"]


def test_start_runs_docker_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """start() must not feed a full ``start_argv`` (``docker`` at argv[0]) back
    into ``_run()``, which would prepend the binary again (``docker docker run``)."""
    runtime = DockerContainerRuntime()
    captured: list[str] = []

    async def fake_run(self: DockerContainerRuntime, *args: str) -> tuple[int, str]:
        captured.extend(args)
        return 0, ""

    monkeypatch.setattr(DockerContainerRuntime, "_run", fake_run)
    asyncio.run(runtime.start(_http_config(), "mcp-gw-ws-poz"))
    assert captured[0] == "run"
    assert "--rm" in captured
    assert "-d" in captured


def test_start_argv_uses_shared_network() -> None:
    runtime = DockerContainerRuntime()
    argv = runtime.start_argv(_http_config(), "mcp-gw-ws-poz")
    net = [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]
    assert net == [settings.mcp_gateway_network]


def test_start_argv_does_not_publish_when_publish_false() -> None:
    runtime = DockerContainerRuntime()
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=False))
    argv = runtime.start_argv(cfg, "mcp-gw-ws-poz")
    assert "-p" not in argv


def test_run_argv_is_still_attached_for_stdio() -> None:
    runtime = DockerContainerRuntime()
    argv = runtime.run_argv(ContainerConfig(image="x"), "mcp-gw-ws-x")
    assert "-i" in argv
    assert "-d" not in argv


def test_env_values_stay_out_of_argv(tmp_path: Path) -> None:
    """The docker argv is world-readable; secrets belong in the env file."""
    runtime = DockerContainerRuntime()
    cfg = _http_config(env={"MCP_PORT": "8045", "SECRET": "s3cret"})
    argv = runtime.start_argv(cfg, "mcp-gw-ws-poz")

    assert "s3cret" not in argv
    env_files = [argv[i + 1] for i, a in enumerate(argv) if a == "--env-file"]
    assert len(env_files) == 1
    env_file = Path(env_files[0])
    try:
        text = env_file.read_text(encoding="utf-8")
    finally:
        asyncio.run(runtime.cleanup_env_files(env_file_paths(argv)))
    assert "SECRET=s3cret" in text.splitlines()
    assert not env_file.exists()


def test_argv_delivery_is_used_when_daemon_cannot_see_our_fs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """docker-outside-of-Docker: the host daemon cannot read our temp files."""
    from mcp_gateway.mcps.runtime import docker as docker_runtime

    monkeypatch.setattr(docker_runtime, "runs_in_container", lambda: True)
    monkeypatch.setattr(settings, "mcp_env_dir", "")
    argv = DockerContainerRuntime().start_argv(
        _http_config(env={"MCP_PORT": "8045", "SECRET": "s3cret"}), "mcp-gw-ws-poz"
    )
    assert "--env-file" not in argv
    assert "SECRET=s3cret" in argv
    assert "MCP_PORT=8045" in argv


def test_env_file_delivery_can_be_forced(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_gateway.mcps.runtime import docker as docker_runtime

    monkeypatch.setattr(docker_runtime, "runs_in_container", lambda: True)
    monkeypatch.setattr(settings, "mcp_env_delivery", "env_file")
    argv = DockerContainerRuntime().start_argv(_http_config(), "mcp-gw-ws-poz")
    assert "--env-file" in argv
    asyncio.run(_cleanup(argv))


def test_shared_env_dir_enables_env_file_under_compose_topology(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mcp_gateway.mcps.runtime import docker as docker_runtime

    monkeypatch.setattr(docker_runtime, "runs_in_container", lambda: True)
    monkeypatch.setattr(settings, "mcp_env_delivery", "auto")
    monkeypatch.setattr(settings, "mcp_env_dir", str(tmp_path / "env"))
    argv = DockerContainerRuntime().start_argv(
        _http_config(env={"SECRET": "s3cret"}), "mcp-gw-ws-poz"
    )

    paths = env_file_paths(argv)
    assert len(paths) == 1
    assert paths[0].parent == tmp_path / "env"
    assert "SECRET=s3cret" not in argv
    assert "s3cret" in paths[0].read_text(encoding="utf-8")
    asyncio.run(_cleanup(argv))
    assert not paths[0].exists()


def test_argv_delivery_can_be_forced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mcp_env_delivery", "argv")
    argv = DockerContainerRuntime().start_argv(_http_config(), "mcp-gw-ws-poz")
    assert "--env-file" not in argv


async def _cleanup(argv: list[str]) -> None:
    await DockerContainerRuntime().cleanup_env_files(env_file_paths(argv))


def test_env_file_paths_ignores_non_env_flags() -> None:
    argv = ["docker", "run", "--env-file", "a.env", "--name", "--env-file"]
    assert env_file_paths(argv) == [Path("a.env")]


# -- endpoint resolution --------------------------------------------------


class _PortRuntime(DockerContainerRuntime):
    """Runtime stub reporting a fixed published host port."""

    def __init__(self, port: int | None) -> None:
        self._port = port

    async def published_port(self, name: str, container_port: int) -> int | None:
        return self._port


def test_resolve_endpoint_network_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mcp_http_address_mode", "network")
    manager = McpManager(runtime=DockerContainerRuntime())
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=False))
    endpoint = asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz"))
    assert endpoint == "http://mcp-gw-ws-poz:8045/mcp"


def test_resolve_endpoint_published_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mcp_http_address_mode", "published")
    manager = McpManager(runtime=_PortRuntime(49153))
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=True))
    endpoint = asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz"))
    assert endpoint == "http://127.0.0.1:49153/mcp"


def test_resolve_endpoint_published_mode_needs_the_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """No port yet (container not up) must not silently dial port 8045."""
    monkeypatch.setattr(settings, "mcp_http_address_mode", "published")
    manager = McpManager(runtime=_PortRuntime(None))
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=True))
    with pytest.raises(ContainerStartFailed, match="did not publish"):
        asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz"))


def test_auto_mode_uses_network_when_containerized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mcp_http_address_mode", "auto")
    manager = McpManager(runtime=_PortRuntime(49153))
    monkeypatch.setattr(manager, "_runs_in_container", lambda: True)
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=True))
    # Containerized gateways resolve container names, so no publish needed.
    endpoint = asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz"))
    assert endpoint == "http://mcp-gw-ws-poz:8045/mcp"


def test_auto_mode_uses_published_port_on_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mcp_http_address_mode", "auto")
    manager = McpManager(runtime=_PortRuntime(49153))
    monkeypatch.setattr(manager, "_runs_in_container", lambda: False)
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=True))
    endpoint = asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz"))
    assert endpoint == "http://127.0.0.1:49153/mcp"


def test_resolve_endpoint_rejects_stdio() -> None:
    manager = McpManager(runtime=DockerContainerRuntime())
    with pytest.raises(ValueError, match="cfg.http"):
        asyncio.run(manager.resolve_endpoint(ContainerConfig(image="x"), "c"))


def test_http_path_is_normalized() -> None:
    assert HttpTarget(container_port=8045, path="mcp").path == "/mcp"
    assert HttpTarget(container_port=8045, path="/mcp").path == "/mcp"


def test_http_port_range_is_validated() -> None:
    with pytest.raises(ValueError):
        HttpTarget(container_port=0)
    with pytest.raises(ValueError):
        HttpTarget(container_port=70000)
