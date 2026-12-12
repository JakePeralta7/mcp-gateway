"""Tests for http-transport MCPs: launch spec, endpoints, env headers, readiness."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from mcp_gateway.config import settings
from mcp_gateway.mcps.catalog import (
    CATALOG,
    EnvVarSpec,
    McpCatalogEntry,
    entry_config,
    get_catalog,
    http_target,
    merge_env,
)
from mcp_gateway.mcps.connection import (
    _MAX_REDIRECTS,
    HttpMcpConnection,
    _ScreenedRedirectTransport,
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
from mcp_gateway.security.http_response_limit import CappedAsyncTransport

# -- env refs -------------------------------------------------------------


def test_env_ref_interpolation_and_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    # interpolate: known refs resolve, unknown refs stay literal so
    # docker/shell can expand them itself.
    assert interpolate("${MCP_PORT}", {"MCP_PORT": "8045"}) == "8045"
    assert interpolate("${NOPE}", {}) == "${NOPE}"
    assert interpolate("plain", {}) == "plain"

    # resolve_env/missing_env_refs resolve against the MCP's OWN env only,
    # never the gateway process environment.
    monkeypatch.delenv("SECRET_TOKEN", raising=False)
    env = {"A": "1", "B": "${SECRET_TOKEN}"}
    assert missing_env_refs(env) == ["SECRET_TOKEN"]
    assert resolve_env(env)["A"] == "1"
    assert resolve_env(env)["B"] == "${SECRET_TOKEN}"

    # A sentinel planted in the process env must not be readable.
    monkeypatch.setenv("SECRET_TOKEN", "from-process")
    assert missing_env_refs(env) == ["SECRET_TOKEN"]
    assert resolve_env(env)["B"] == "${SECRET_TOKEN}"

    # Own-env references (including chained ones) still resolve.
    own = {"BASE": "https://svc", "URL": "${BASE}/v1", "FULL": "${URL}/items"}
    assert missing_env_refs(own) == []
    assert resolve_env(own) == {
        "BASE": "https://svc",
        "URL": "https://svc/v1",
        "FULL": "https://svc/v1/items",
    }


# -- http headers ---------------------------------------------------------


def test_resolve_headers_interpolates() -> None:
    headers = resolve_headers({"Authorization": "Bearer ${TOK}"}, {"TOK": "s3cret"})
    assert headers == {"Authorization": "Bearer s3cret"}


def test_resolve_headers_drops_header_with_missing_var() -> None:
    # A half-resolved header would send "Bearer None" upstream.
    assert resolve_headers({"Authorization": "Bearer ${TOK}"}, {}) == {}


def test_snapshot_masks_literal_header_secret_and_env() -> None:
    """GT4: the container_json snapshot masks http.headers values (keys kept).

    A header may carry a literal credential instead of an ``${ENV}``
    template; it must not persist plaintext in the snapshot row.
    """
    from mcp_gateway.api.mcps import _snapshot

    cfg = ContainerConfig(
        image="test:latest",
        env={"TOK": "env-secret-value"},
        http=HttpTarget(
            container_port=8045,
            path="/mcp",
            headers={"Authorization": "Bearer literal-header-secret"},
        ),
    )
    snapshot = _snapshot(cfg)
    assert snapshot["env"] == {"TOK": ""}
    assert snapshot["http"]["headers"] == {"Authorization": ""}
    assert "literal-header-secret" not in repr(snapshot)
    assert "env-secret-value" not in repr(snapshot)
    # The live config handed to the snapshot is not mutated.
    assert cfg.http is not None
    assert cfg.http.headers["Authorization"] == "Bearer literal-header-secret"


async def test_mcp_to_out_strips_literal_header_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GT4: mcp_to_out (admin view) strips http headers, not just member views."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from mcp_gateway.api.mcps import _snapshot
    from mcp_gateway.api.services import mcp_to_out

    entry = McpCatalogEntry(
        key="gt4-literal-headers",
        name="GT4 literal headers",
        description="",
        image="test:latest",
        env=(EnvVarSpec(name="TOK", secret=True),),
        transport="http",
        container_port=8045,
        path="/mcp",
        headers={"Authorization": "Bearer literal-header-secret"},
    )
    monkeypatch.setitem(CATALOG, entry.key, entry)
    cfg = entry_config(entry, {"TOK": "env-secret-value"})
    assert cfg.http is not None
    assert cfg.http.headers["Authorization"] == "Bearer literal-header-secret"

    now = datetime.now(UTC)
    mcp = SimpleNamespace(
        id=99,
        name="lit",
        description=None,
        transport="http",
        container_json=_snapshot(cfg),
        env={"TOK": "env-secret-value"},
        catalog_key=entry.key,
        workspace_id=1,
        workspace=None,
        persistent=False,
        data_path=None,
        enabled=False,
        created_at=now,
        updated_at=now,
    )
    # Snapshot row itself: header key kept, literal value gone.
    assert mcp.container_json["http"]["headers"] == {"Authorization": ""}
    assert "literal-header-secret" not in repr(mcp.container_json)

    class _Manager:
        def handle(self, _mcp_id: int) -> None:
            return None

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(manager=_Manager()))
    )
    out = await mcp_to_out(mcp, request)
    assert out.container.http is not None
    assert out.container.http.headers == {}
    assert "literal-header-secret" not in repr(out)
    assert "env-secret-value" not in repr(out)
    assert out.redacted_env == ["TOK"]

    member_out = await mcp_to_out(mcp, request, redact_all=True)
    assert member_out.container.http is not None
    assert member_out.container.http.headers == {}
    assert "literal-header-secret" not in repr(member_out)


def _literal_header_entry() -> McpCatalogEntry:
    return McpCatalogEntry(
        key="gt4-literal-headers",
        name="GT4 literal headers",
        description="",
        image="test:latest",
        env=(EnvVarSpec(name="TOK", secret=True),),
        transport="http",
        container_port=8045,
        path="/mcp",
        headers={"Authorization": "Bearer literal-header-secret"},
    )


async def test_member_workspace_catalog_strips_literal_header_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GT4 fix round 1: the member workspace-catalog route strips header values.

    ``api/services.catalog_entry_out`` is dual-use (admin mcps router and
    the member-facing ``GET /api/workspaces/{id}/mcp-catalog``); the member
    route must not echo a literal header credential to workspace members.
    """
    from mcp_gateway.api import user_resources

    entry = _literal_header_entry()
    monkeypatch.setattr(user_resources, "list_catalog", lambda: [entry])

    out = await user_resources.list_workspace_mcp_catalog(1, membership=None)
    assert len(out) == 1
    assert out[0].key == entry.key
    assert out[0].headers == {}
    serialized = "".join(o.model_dump_json() for o in out)
    assert "literal-header-secret" not in serialized


def test_admin_catalog_serializers_still_return_headers() -> None:
    """Admin paths unchanged: both admin serializers round-trip header values.

    The admin catalog editor (``api/schemas/catalog.py``) keeps its
    GET→PUT round-trip contract, and the admin mcps catalog view keeps
    the default (non-stripping) ``api/services.catalog_entry_out``.
    """
    from mcp_gateway.api.schemas.catalog import catalog_entry_out as admin_editor_out
    from mcp_gateway.api.services import catalog_entry_out as services_out

    entry = _literal_header_entry()
    expected = {"Authorization": "Bearer literal-header-secret"}
    assert admin_editor_out(entry).headers == expected
    assert services_out(entry).headers == expected
    # Opt-in member stripping is the only difference.
    assert services_out(entry, strip_headers=True).headers == {}


# -- catalog --------------------------------------------------------------


def test_every_http_entry_has_a_port() -> None:
    for entry in CATALOG.values():
        if entry.is_http:
            assert entry.container_port is not None, entry.key


def test_entry_config_wires_http_target_and_network() -> None:
    entry = get_catalog("poznote")
    assert entry is not None
    cfg = entry_config(entry, {})
    assert isinstance(cfg, ContainerConfig)
    assert cfg.http is not None
    assert cfg.http.container_port == 8045
    assert cfg.network == settings.mcp_gateway_network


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

    # entry_config merges user env the same way (over any declared default).
    poznote = get_catalog("poznote")
    assert poznote is not None
    cfg = entry_config(poznote, {"POZNOTE_API_URL": "https://notes.example.com/api/v1"})
    assert cfg.env["POZNOTE_API_URL"] == "https://notes.example.com/api/v1"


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
    # ... on the shared gateway network.
    net = [argv[i + 1] for i, a in enumerate(argv) if a == "--network"]
    assert net == [settings.mcp_gateway_network]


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


@pytest.mark.parametrize(
    ("in_container", "delivery", "use_shared_dir", "expect_env_file"),
    [
        # docker-outside-of-Docker: the host daemon cannot read our temp files.
        pytest.param(True, "auto", False, False, id="argv-when-daemon-cannot-see-fs"),
        pytest.param(True, "env_file", False, True, id="env-file-forced"),
        # A shared env dir makes env files usable under the Compose topology.
        pytest.param(True, "auto", True, True, id="shared-env-dir"),
        pytest.param(False, "argv", False, False, id="argv-forced"),
    ],
)
def test_env_delivery_matrix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    in_container: bool,
    delivery: str,
    use_shared_dir: bool,
    expect_env_file: bool,
) -> None:
    from mcp_gateway.mcps.runtime import docker as docker_runtime

    monkeypatch.setattr(docker_runtime, "runs_in_container", lambda: in_container)
    monkeypatch.setattr(settings, "mcp_env_delivery", delivery)
    monkeypatch.setattr(
        settings, "mcp_env_dir", str(tmp_path / "env") if use_shared_dir else ""
    )
    argv = DockerContainerRuntime().start_argv(
        _http_config(env={"MCP_PORT": "8045", "SECRET": "s3cret"}), "mcp-gw-ws-poz"
    )

    if not expect_env_file:
        assert "--env-file" not in argv
        assert "SECRET=s3cret" in argv
        assert "MCP_PORT=8045" in argv
        return

    paths = env_file_paths(argv)
    assert len(paths) == 1
    assert "SECRET=s3cret" not in argv
    if use_shared_dir:
        assert paths[0].parent == tmp_path / "env"
        assert "s3cret" in paths[0].read_text(encoding="utf-8")
    asyncio.run(_cleanup(argv))
    assert not paths[0].exists()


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


@pytest.mark.parametrize(
    ("mode", "port", "publish", "in_container", "expected"),
    [
        pytest.param(
            "network", 49153, False, None, "http://mcp-gw-ws-poz:8045/mcp", id="network"
        ),
        pytest.param(
            "published",
            49153,
            True,
            None,
            "http://127.0.0.1:49153/mcp",
            id="published",
        ),
        # No port yet (container not up) must not silently dial port 8045.
        pytest.param("published", None, True, None, None, id="published-missing-port"),
        # Containerized gateways resolve container names, so no publish needed.
        pytest.param(
            "auto", 49153, True, True, "http://mcp-gw-ws-poz:8045/mcp", id="auto-containerized"
        ),
        pytest.param(
            "auto", 49153, True, False, "http://127.0.0.1:49153/mcp", id="auto-on-host"
        ),
    ],
)
def test_resolve_endpoint_matrix(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    port: int | None,
    publish: bool,
    in_container: bool | None,
    expected: str | None,
) -> None:
    monkeypatch.setattr(settings, "mcp_http_address_mode", mode)
    manager = McpManager(runtime=_PortRuntime(port))
    if in_container is not None:
        monkeypatch.setattr(manager, "_runs_in_container", lambda: in_container)
    cfg = _http_config(http=HttpTarget(container_port=8045, path="/mcp", publish=publish))

    if expected is None:
        with pytest.raises(ContainerStartFailed, match="did not publish"):
            asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz"))
    else:
        assert asyncio.run(manager.resolve_endpoint(cfg, "mcp-gw-ws-poz")) == expected


def test_resolve_endpoint_rejects_stdio() -> None:
    manager = McpManager(runtime=DockerContainerRuntime())
    with pytest.raises(ValueError, match="cfg.http"):
        asyncio.run(manager.resolve_endpoint(ContainerConfig(image="x"), "c"))


def test_http_target_validation() -> None:
    # Paths are normalized to a leading slash.
    assert HttpTarget(container_port=8045, path="mcp").path == "/mcp"
    assert HttpTarget(container_port=8045, path="/mcp").path == "/mcp"

    # Ports must be in range.
    with pytest.raises(ValueError):
        HttpTarget(container_port=0)
    with pytest.raises(ValueError):
        HttpTarget(container_port=70000)


# -- screened redirects ---------------------------------------------------
#
# The gateway process must never blindly follow redirects from an HTTP MCP
# server: only 307/308 hops that stay on the resolved endpoint origin
# (container name:port, or published 127.0.0.1:port) may be followed, at
# most _MAX_REDIRECTS times, and credential headers never leave that origin.

_NETWORK_ENDPOINT = "http://mcp-gw-ws-poz:8045/mcp"
_PUBLISHED_ENDPOINT = "http://127.0.0.1:49153/mcp"
_CREDENTIALS = {"Authorization": "Bearer s3cret"}


def _screened_client(handler, endpoint: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=_ScreenedRedirectTransport(httpx.MockTransport(handler), endpoint),
        follow_redirects=False,
    )


def _recording_handler(seen: list[dict], responder):
    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "method": request.method,
                "url": str(request.url),
                "body": await request.aread(),
                "authorization": request.headers.get("authorization"),
            }
        )
        return responder(request, len(seen))

    return handler


@pytest.mark.parametrize("status", [302, 307], ids=["302", "307"])
async def test_redirect_to_cloud_metadata_not_followed(status: int) -> None:
    seen: list[dict] = []

    def responder(request: httpx.Request, count: int) -> httpx.Response:
        return httpx.Response(
            status, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
        )

    handler = _recording_handler(seen, responder)
    async with _screened_client(handler, _NETWORK_ENDPOINT) as client:
        response = await client.post(
            _NETWORK_ENDPOINT, json={"method": "ping"}, headers=_CREDENTIALS
        )

    assert response.status_code == status  # returned unfollowed, as httpx does
    assert len(seen) == 1  # no second request ever reached the metadata address
    assert seen[0]["authorization"] == "Bearer s3cret"  # sent only to the endpoint


@pytest.mark.parametrize("status", [302, 307], ids=["302", "307"])
async def test_redirect_to_other_loopback_port_not_followed(status: int) -> None:
    seen: list[dict] = []

    def responder(request: httpx.Request, count: int) -> httpx.Response:
        return httpx.Response(status, headers={"Location": "http://127.0.0.1:9999/admin"})

    handler = _recording_handler(seen, responder)
    async with _screened_client(handler, _PUBLISHED_ENDPOINT) as client:
        response = await client.post(
            _PUBLISHED_ENDPOINT, json={"method": "ping"}, headers=_CREDENTIALS
        )

    assert response.status_code == status
    assert len(seen) == 1  # a different published port is a different origin


@pytest.mark.parametrize(
    ("endpoint", "location", "status", "expected_url"),
    [
        pytest.param(
            _NETWORK_ENDPOINT,
            "http://mcp-gw-ws-poz:8045/mcp/",
            307,
            "http://mcp-gw-ws-poz:8045/mcp/",
            id="network-307",
        ),
        pytest.param(
            _NETWORK_ENDPOINT,
            "/mcp/",
            308,
            "http://mcp-gw-ws-poz:8045/mcp/",
            id="network-relative-308",
        ),
        pytest.param(
            _PUBLISHED_ENDPOINT,
            "http://127.0.0.1:49153/other",
            307,
            "http://127.0.0.1:49153/other",
            id="published-307",
        ),
    ],
)
async def test_same_origin_redirect_is_followed(
    endpoint: str, location: str, status: int, expected_url: str
) -> None:
    seen: list[dict] = []

    def responder(request: httpx.Request, count: int) -> httpx.Response:
        if count == 1:
            return httpx.Response(status, headers={"Location": location})
        return httpx.Response(200, json={"ok": True})

    handler = _recording_handler(seen, responder)
    async with _screened_client(handler, endpoint) as client:
        response = await client.post(
            endpoint, json={"method": "ping", "id": 1}, headers=_CREDENTIALS
        )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert len(seen) == 2
    # 307/308 preserve method and body; same-origin hops keep credentials.
    assert [entry["method"] for entry in seen] == ["POST", "POST"]
    assert seen[0]["body"] == seen[1]["body"] != b""
    assert seen[1]["authorization"] == "Bearer s3cret"
    assert seen[1]["url"] == expected_url


async def test_redirect_loop_terminates_at_bound() -> None:
    seen: list[dict] = []

    def responder(request: httpx.Request, count: int) -> httpx.Response:
        return httpx.Response(307, headers={"Location": _NETWORK_ENDPOINT})

    handler = _recording_handler(seen, responder)
    async with _screened_client(handler, _NETWORK_ENDPOINT) as client:
        with pytest.raises(httpx.TooManyRedirects):
            await client.get(_NETWORK_ENDPOINT)

    assert len(seen) == _MAX_REDIRECTS + 1  # initial request + bounded follows


async def test_redirect_with_userinfo_not_followed() -> None:
    seen: list[dict] = []

    def responder(request: httpx.Request, count: int) -> httpx.Response:
        return httpx.Response(
            307, headers={"Location": "http://user:pass@mcp-gw-ws-poz:8045/mcp/"}
        )

    handler = _recording_handler(seen, responder)
    async with _screened_client(handler, _NETWORK_ENDPOINT) as client:
        response = await client.get(_NETWORK_ENDPOINT)

    assert response.status_code == 307
    assert len(seen) == 1


async def test_request_outside_endpoint_origin_refused() -> None:
    seen: list[dict] = []
    handler = _recording_handler(seen, lambda request, count: httpx.Response(200))
    async with _screened_client(handler, _NETWORK_ENDPOINT) as client:
        with pytest.raises(httpx.RequestError):
            await client.get("http://169.254.169.254/latest/meta-data/")

    assert seen == []  # refused before the inner transport was ever called


async def test_non_redirect_response_passes_through() -> None:
    seen: list[dict] = []
    handler = _recording_handler(
        seen, lambda request, count: httpx.Response(404, json={"error": "nope"})
    )
    async with _screened_client(handler, _NETWORK_ENDPOINT) as client:
        response = await client.post(_NETWORK_ENDPOINT, json={"method": "ping"})

    assert response.status_code == 404
    assert response.json() == {"error": "nope"}
    assert len(seen) == 1


def test_http_client_screens_redirects_and_caps_bodies() -> None:
    conn = HttpMcpConnection(
        DockerContainerRuntime(), _http_config(), "mcp-gw-ws-poz", in_container=False
    )
    client = conn._http_client(_http_config(), _NETWORK_ENDPOINT)
    try:
        assert client.follow_redirects is False  # never blind-follow at client level
        transport = client._transport  # noqa: SLF001 - wiring assertion on our own client
        assert isinstance(transport, _ScreenedRedirectTransport)
        assert transport._allowed_origin == ("http", "mcp-gw-ws-poz", 8045)  # noqa: SLF001
        assert isinstance(transport._inner, CappedAsyncTransport)  # noqa: SLF001
        assert isinstance(transport._inner._inner, httpx.AsyncHTTPTransport)  # noqa: SLF001
    finally:
        asyncio.run(client.aclose())
