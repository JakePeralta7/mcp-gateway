"""Catalog network allowlist and env-interpolation scrub (Task 4).

The network rule lives on ``CatalogEntryModel``, the shared validator for
shipped YAML loading, the admin API schema (``CatalogEntryIn`` subclass),
``catalog_store.validate_and_build`` (DB CRUD), and DB row reload
(``entry_from_row``) - so each entry point is exercised here directly.
"""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.api.schemas.catalog import CatalogEntryIn
from app.config import settings
from app.mcps.catalog import CatalogEntryModel, get_catalog, load_catalog, merge_env
from app.mcps.catalog_store import CatalogError, validate_and_build
from app.mcps.diagnostics import resolve_env
from app.mcps.runtime import (
    ContainerConfig,
    ContainerMount,
    ContainerVolume,
    DockerContainerRuntime,
    HttpTarget,
)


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
    model = CatalogEntryModel.model_validate(_payload(network=settings.mcp_gateway_network))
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


_WRITE_PATHS = {
    # The admin schema subclasses CatalogEntryModel and the store shares it.
    "catalog_model": (CatalogEntryModel.model_validate, ValidationError),
    "admin_api_schema": (CatalogEntryIn.model_validate, ValidationError),
    "catalog_store": (validate_and_build, CatalogError),
}


_DISALLOWED_NETWORKS = ("host", "bridge", "arbitrary-net")


def test_every_catalog_write_path_rejects_disallowed_network() -> None:
    # One validator backs the model, the admin schema and the store: pin the
    # same contract at every entry point, and name the failing case so a
    # failure stays as diagnosable as the former parametrized matrix.
    for write_path, (validate, error) in _WRITE_PATHS.items():
        for network in _DISALLOWED_NETWORKS:
            try:
                validate(_payload(network=network))
            except error as exc:
                assert "network" in str(exc), f"{write_path}/{network}: {exc}"
            else:
                pytest.fail(f"{write_path} accepted disallowed network {network!r}")


_KEY_ERROR = (
    "key must be 2-100 lowercase letters, digits, hyphens or underscores, "
    "starting with a letter or digit"
)


@pytest.mark.parametrize("key", ["a", "-bad", "Bad", "has space", "a" * 101])
def test_key_validation_is_shared_by_api_schema_and_store(key: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(_KEY_ERROR)):
        CatalogEntryIn.model_validate(_payload(key=key))
    with pytest.raises(CatalogError, match=re.escape(_KEY_ERROR)):
        validate_and_build(_payload(key=key))


def test_shipped_yaml_with_host_network_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "badnet.yaml").write_text(
        "key: badnet\nname: Bad Net\nimage: example/bad:latest\nnetwork: host\n",
        encoding="utf-8",
    )
    (tmp_path / "goodnet.yaml").write_text(
        "key: goodnet\nname: Good Net\nimage: example/good:latest\nnetwork: none\n",
        encoding="utf-8",
    )
    catalog = load_catalog(tmp_path)
    assert set(catalog) == {"goodnet"}
    assert catalog["goodnet"].network == "none"


# -- shipped read-only defaults ------------------------------------------


def test_forgejo_catalog_defaults_to_read_only() -> None:
    entry = get_catalog("forgejo")
    assert entry is not None
    spec = next(v for v in entry.env if v.name == "FORGEJO_READ_ONLY")
    assert spec.required is False
    assert spec.default == "true"
    assert spec.secret is False
    assert merge_env(entry, {})["FORGEJO_READ_ONLY"] == "true"
    assert merge_env(entry, {"FORGEJO_READ_ONLY": "false"})["FORGEJO_READ_ONLY"] == "false"


def test_clickhouse_catalog_allow_write_access_defaults_false() -> None:
    # Entry presence also proves the shipped YAML validates against the
    # catalog schema (load_catalog skips entries that fail validation).
    entry = get_catalog("clickhouse")
    assert entry is not None
    spec = next(v for v in entry.env if v.name == "CLICKHOUSE_ALLOW_WRITE_ACCESS")
    assert spec.required is False
    assert spec.default == "false"
    assert spec.secret is False
    assert "execute_sql" in spec.description
    assert merge_env(entry, {})["CLICKHOUSE_ALLOW_WRITE_ACCESS"] == "false"
    overridden = merge_env(entry, {"CLICKHOUSE_ALLOW_WRITE_ACCESS": "true"})
    assert overridden["CLICKHOUSE_ALLOW_WRITE_ACCESS"] == "true"


def test_clickhouse_catalog_user_requires_dedicated_least_privilege() -> None:
    entry = get_catalog("clickhouse")
    assert entry is not None
    spec = next(v for v in entry.env if v.name == "CLICKHOUSE_USER")
    assert "dedicated least-privilege" in spec.description
    assert "SELECT-only" in spec.description


def test_clickhouse_image_is_version_tag_digest_pinned() -> None:
    entry = get_catalog("clickhouse")
    assert entry is not None
    assert ":latest" not in entry.image
    assert re.fullmatch(
        r"ghcr\.io/jakeperalta7/clickhouse-mcp:0\.1\.0@sha256:[0-9a-f]{64}",
        entry.image,
    )


def test_github_catalog_toolsets_default_is_the_explicit_t16_list() -> None:
    # T16/D2: the explicit expansion of the upstream v2.3.0 default
    # toolsets plus actions (50 agent-visible tools). Spelling the list
    # out pins the surface: a future upstream `default` expansion must
    # not silently enable new toolsets here. See the header comment in
    # catalog_data/github.yaml and docs/content/security/index.md.
    entry = get_catalog("github")
    assert entry is not None
    spec = next(v for v in entry.env if v.name == "GITHUB_TOOLSETS")
    assert spec.required is False
    assert spec.secret is False
    assert spec.default == "context,repos,issues,pull_requests,users,copilot,actions"
    assert merge_env(entry, {})["GITHUB_TOOLSETS"] == (
        "context,repos,issues,pull_requests,users,copilot,actions"
    )


def test_github_catalog_token_description_targets_fine_grained_pat() -> None:
    entry = get_catalog("github")
    assert entry is not None
    spec = next(v for v in entry.env if v.name == "GITHUB_PERSONAL_ACCESS_TOKEN")
    assert spec.required is True
    assert spec.secret is True
    assert spec.default is None
    assert "fine-grained" in spec.description.lower()
    assert "classic" in spec.description.lower()
    assert "deprecated" in spec.description.lower()


def test_github_image_remains_digest_pinned_v230() -> None:
    entry = get_catalog("github")
    assert entry is not None
    assert ":latest" not in entry.image
    assert entry.image == (
        "ghcr.io/github/github-mcp-server:v2.3.0@sha256:"
        "f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6"
    )


def test_s3_catalog_read_only_is_visible_and_defaults_false() -> None:
    entry = get_catalog("s3")
    assert entry is not None
    spec = next(v for v in entry.env if v.name == "S3_READ_ONLY")
    assert spec.required is False
    assert spec.default == "false"
    assert spec.secret is False
    assert "D3" in spec.description
    assert merge_env(entry, {})["S3_READ_ONLY"] == "false"
    assert merge_env(entry, {"S3_READ_ONLY": "true"})["S3_READ_ONLY"] == "true"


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


# -- image reference validation (argv injection) -----------------------------
#
# The image lands in `docker run` argv with no `--` separator, so a leading
# dash would be parsed as a CLI flag. Both the runtime config and the catalog
# model must reject anything that is not a well-formed image reference.

_DIGEST64 = "0123456789abcdef" * 4
_SHIPPED_IMAGES = sorted({e.image for e in load_catalog().values()})


@pytest.mark.parametrize(
    "image",
    [
        "--volume=/:/host",
        "--privileged",
        "-x",
        "alpine latest",
        "alpine:",
        "ghcr.io/x/y@sha256:nothex",
        "/absolute/path",
        "UPPER/img",
    ],
)
def test_image_rejected_by_runtime_config(image: str) -> None:
    with pytest.raises(ValidationError, match="image"):
        ContainerConfig(image=image)


@pytest.mark.parametrize(
    "image",
    [
        "--volume=/:/host",
        "--privileged",
        "-x",
        "alpine latest",
        "alpine:",
        "ghcr.io/x/y@sha256:nothex",
        "/absolute/path",
        "UPPER/img",
    ],
)
def test_image_rejected_by_catalog_model(image: str) -> None:
    with pytest.raises(ValidationError, match="image"):
        CatalogEntryModel.model_validate(_payload(image=image))


@pytest.mark.parametrize(
    "image",
    [
        f"ghcr.io/x/y@sha256:{_DIGEST64}",
        "localhost:5000/y:1",
        "alpine",
        "alpine:3.19",
        "mcp/duckduckgo",
        "example/test:latest",
    ],
)
def test_image_accepted(image: str) -> None:
    assert ContainerConfig(image=image).image == image
    assert CatalogEntryModel.model_validate(_payload(image=image)).image == image


@pytest.mark.parametrize("image", _SHIPPED_IMAGES)
def test_every_shipped_catalog_image_is_valid(image: str) -> None:
    # Ground truth: whatever the shipped YAML carries must stay valid.
    assert ContainerConfig(image=image).image == image
    assert CatalogEntryModel.model_validate(_payload(image=image)).image == image


# -- shipped catalog digest enforcement (T21a) ------------------------------
#
# Every shipped catalog image must be repo:tag@sha256:<64 lowercase hex>.
# A floating :latest tag is allowed only for keys in the explicit
# allowlist below, each with its reason; floating one without an entry
# (or retagging an entry to latest) fails this suite.

_FLOATING_LATEST_ALLOWLIST: dict[str, str] = {
    "dispatch": "own GHCR latest track; digest-pinned, versioned tag deferred",
    "duckduckgo": "Docker Hub mcp/* image; explicit latest+digest pinned at T21a",
    "everything": "Docker Hub mcp/* image; explicit latest+digest pinned at T21a",
    "fetch": "Docker Hub mcp/* image; explicit latest+digest pinned at T21a",
    "forgejo": "own GHCR latest track; digest-pinned, versioned tag deferred",
    "huggingface": "own GHCR latest track; digest pinned at T21a, tag deferred",
    "memory": "Docker Hub mcp/* image; explicit latest+digest pinned at T21a",
    "playwright": "Docker Hub mcp/* image; explicit latest+digest pinned at T21a",
    "poznote": "third-party GHCR latest track; digest-pinned, retag out of scope",
    "s3": "own GHCR latest track; digest-pinned, versioned tag deferred",
    "searxng": "own GHCR latest track; digest pinned at T21a, tag deferred",
    "sequential-thinking": "Docker Hub mcp/* image; pinned latest+digest at T21a",
    "time": "Docker Hub mcp/* image; explicit latest+digest pinned at T21a",
    "truenas": "own GHCR latest track; digest-pinned, versioned tag deferred",
    "youtube-transcript": "Docker Hub mcp/* image; pinned latest+digest at T21a",
}

_CATALOG_DATA_DIR = Path(resources.files("app.mcps.catalog_data"))
_SHIPPED_CATALOG_KEYS = sorted(load_catalog())


def _image_tag_and_digest(image: str) -> tuple[str | None, str | None]:
    """Split repo[:tag][@digest]; a tag only counts after the last /."""
    without_digest, at, digest = image.partition("@")
    last_colon = without_digest.rfind(":")
    tag = None
    if last_colon > without_digest.rfind("/"):
        tag = without_digest[last_colon + 1 :]
    return tag, digest if at else None


def test_every_shipped_catalog_yaml_file_loads() -> None:
    # load_catalog() silently skips invalid files; require file/catalog parity
    # so the parametrized pinning test below cannot miss a shipped entry.
    files = {p.stem for p in _CATALOG_DATA_DIR.glob("*.y*ml")}
    assert files == set(load_catalog())


@pytest.mark.parametrize("key", _SHIPPED_CATALOG_KEYS)
def test_every_shipped_catalog_image_is_tag_and_digest_pinned(key: str) -> None:
    entry = get_catalog(key)
    assert entry is not None
    tag, digest = _image_tag_and_digest(entry.image)
    assert tag, f"{key}: image must carry an explicit tag: {entry.image}"
    assert digest is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", digest), (
        f"{key}: image must carry @sha256:<64 lowercase hex>: {entry.image}"
    )
    if tag == "latest":
        assert key in _FLOATING_LATEST_ALLOWLIST, (
            f"{key}: floating :latest is only allowed via the T21a allowlist "
            f"in this test (add a reasoned entry or pin a version tag): {entry.image}"
        )


def test_floating_latest_allowlist_has_no_stale_keys() -> None:
    catalog = load_catalog()
    for key, reason in sorted(_FLOATING_LATEST_ALLOWLIST.items()):
        assert reason.strip(), f"{key}: allowlist entry must carry a reason"
        entry = catalog.get(key)
        assert entry is not None, f"{key}: allowlisted key not in shipped catalog"
        tag, _digest = _image_tag_and_digest(entry.image)
        assert tag == "latest", f"{key}: allowlisted as floating latest but image is {entry.image}"


# -- data_path / mount / volume path validation ------------------------------
#
# These values are interpolated into `--mount type=...,source=...,target=...`,
# so a comma would inject extra mount-spec fields. Paths must be absolute.


@pytest.mark.parametrize(
    "data_path",
    ["/data,x", "relative/data", "data", "/data with space", "/data\tx", ""],
)
def test_catalog_rejects_bad_data_path(data_path: str) -> None:
    with pytest.raises(ValidationError, match="data_path"):
        CatalogEntryModel.model_validate(_payload(data_path=data_path))


@pytest.mark.parametrize("data_path", [None, "/data", "/var/www/html/data"])
def test_catalog_accepts_good_data_path(data_path: str | None) -> None:
    assert CatalogEntryModel.model_validate(_payload(data_path=data_path)).data_path == data_path


def test_shipped_data_paths_are_absolute() -> None:
    for entry in load_catalog().values():
        if entry.data_path is not None:
            assert entry.data_path.startswith("/"), entry.key


@pytest.mark.parametrize(
    "kwargs",
    [
        {"host": "relative/path", "container": "/data"},
        {"host": "/host/path", "container": "relative"},
        {"host": "/host,x", "container": "/data"},
        {"host": "/host\tpath", "container": "/data"},
        {"host": "/host\npath", "container": "/data"},
        {"host": "/host/path", "container": "/data,x"},
        {"host": "/host/path", "container": "/data with space"},
    ],
)
def test_container_mount_rejects_bad_paths(kwargs: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="mount"):
        ContainerMount(**kwargs)


def test_container_mount_accepts_absolute_paths() -> None:
    mount = ContainerMount(host="/host/path", container="/data")
    assert mount.host == "/host/path"
    assert mount.container == "/data"
    # Bind sources come from the host filesystem, so a Windows drive path is
    # absolute too (the gateway may drive a Windows Docker daemon).
    win = ContainerMount(host=r"C:\certs\ca.pem", container="/etc/ca.pem")
    assert win.host == r"C:\certs\ca.pem"
    # Spaces are allowed in host paths: argv is exec'd as a list and only a
    # comma can inject into the --mount spec. Real Windows profiles contain
    # spaces (e.g. the CA bundle under %TEMP%).
    spaced = ContainerMount(host="/host path/with space/ca.pem", container="/data")
    assert spaced.host == "/host path/with space/ca.pem"
    win_spaced = ContainerMount(host=r"C:\Users\First Last\ca-bundle.pem", container="/etc/ca.pem")
    assert win_spaced.host == r"C:\Users\First Last\ca-bundle.pem"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "vol,x", "container": "/data"},
        {"name": "-leading-dash", "container": "/data"},
        {"name": "vol name", "container": "/data"},
        {"name": "good-name", "container": "relative"},
        {"name": "good-name", "container": "/data,x"},
    ],
)
def test_container_volume_rejects_bad_fields(kwargs: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="volume"):
        ContainerVolume(**kwargs)


def test_container_volume_accepts_named_volume() -> None:
    vol = ContainerVolume(name="mcp-gw-ws-x-data", container="/data")
    assert vol.name == "mcp-gw-ws-x-data"
    assert vol.container == "/data"
