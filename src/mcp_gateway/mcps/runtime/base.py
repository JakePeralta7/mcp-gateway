"""Shared types and protocol for container runtimes."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol

from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from mcp_gateway.mcps.diagnostics import McpDiagnostic

logger = logging.getLogger(__name__)

#: Built-in network modes. Anything else is treated as the name of a
#: user-defined network, which must exist (see ``ContainerRuntime.ensure_network``)
#: and is the only kind that provides DNS resolution between containers.
BUILTIN_NETWORKS = frozenset({"none", "bridge", "host"})

#: Catalog tier keyword for the isolated egress tier (T24a). A catalog entry
#: declaring ``network: egress`` joins the egress-tier Docker network instead
#: of the shared gateway network; the gateway app itself is never attached to
#: that network, so egress-tier MCPs can reach their upstreams but cannot
#: resolve or dial the app, Jaeger, or gateway-tier HTTP MCPs. The keyword is
#: rename-proof (unlike a literal network name): it always resolves to the
#: configured egress network (``settings.mcp_egress_network``).
EGRESS_NETWORK_TIER = "egress"

#: Default egress-tier network name, matching the ``mcp-egress-net`` network
#: declared in the shipped ``compose.yaml``.
DEFAULT_EGRESS_NETWORK = "mcp-egress-net"

#: Catalog tier keyword for the proxied egress tier (T24b). An entry declaring
#: ``network: proxied`` joins an internal network with no NAT route; its only
#: outbound path is the allowlisting Squid forward proxy (``egress-proxy``
#: service, CONNECT tunneling to allowlisted destinations on port 443 only).
#: The ``egress`` keyword above keeps its T24a meaning (open NAT bridge), so
#: every T24a literal and persisted snapshot resolves exactly as before.
PROXIED_NETWORK_TIER = "proxied"

#: Default proxied-tier network name, matching the ``mcp-proxied-egress-net``
#: network declared in the shipped ``compose.yaml`` (internal: true).
DEFAULT_PROXIED_NETWORK = "mcp-proxied-egress-net"

#: Compose service name of the egress forward proxy. Proxied-tier containers
#: reach it by this DNS name on the proxied network (see ``EGRESS_PROXY_URL``).
EGRESS_PROXY_SERVICE = "egress-proxy"

#: Port the egress forward proxy listens on (Squid http_port).
EGRESS_PROXY_PORT = 3128

#: Proxy URL injected into proxied-tier containers' environment at launch.
EGRESS_PROXY_URL = f"http://{EGRESS_PROXY_SERVICE}:{EGRESS_PROXY_PORT}"


def env_file_paths(argv: Iterable[str]) -> list[Path]:
    """Return the env-file paths referenced by a built ``docker/podman run`` argv.

    Lets callers hand the exact files to :meth:`ContainerRuntime.cleanup_env_files`
    instead of clearing every pending file, which would race other MCPs whose
    ``run`` has not read its env file yet.
    """
    args = list(argv)
    return [Path(args[i + 1]) for i, arg in enumerate(args[:-1]) if arg == "--env-file"]


def validate_env_vars(env: dict[str, str]) -> None:
    """M4: Validate environment variables to prevent injection attacks.

    Rejects env keys/values containing newlines or NUL bytes, which could
    break env-file format or be used in shell injection attacks.

    Raises:
        ValueError: if any key or value contains forbidden characters
    """
    for key, value in env.items():
        # Reject keys containing '=' (would break KEY=VALUE format)
        if "=" in key:
            raise ValueError(f"env key contains '=': {key}")
        # Reject keys or values containing newlines (would break env-file format)
        if "\n" in key or "\r" in key:
            raise ValueError(f"env key contains newline: {key}")
        if "\n" in value or "\r" in value:
            raise ValueError(f"env value contains newline for key {key}")
        # Reject NUL bytes (would terminate string in C/shell)
        if "\x00" in key or "\x00" in value:
            raise ValueError(f"env key/value contains NUL byte for key {key}")


# --- image reference & mount path validation -------------------------------
#
# ``ContainerConfig.image`` is appended to the ``docker/podman run`` argv with
# no ``--`` separator, and mount/volume fields are interpolated into the
# ``--mount type=...,source=...,target=...`` mini-language. Without validation
# there, a catalog entry carrying e.g. ``image="--volume=/:/host"`` would be
# parsed by the CLI as flags, and a comma in a path would inject extra mount
# fields. These helpers are the single implementation shared by the runtime
# models here and the catalog model (``CatalogEntryModel``), so every write
# path (shipped YAML, admin API, catalog store, DB row reload, stored
# launch-config snapshots) enforces the same rules.

_IMAGE_COMPONENT_RE = re.compile(r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*")
_IMAGE_TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_IMAGE_DIGEST_RE = re.compile(r"([A-Za-z0-9]+(?:[.+_+-][A-Za-z0-9]+)*):([0-9a-fA-F]+)")
_REGISTRY_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_VOLUME_NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_WINDOWS_DRIVE_RE = re.compile(r"[A-Za-z]:[\\/]")
# Hex length per well-known digest algorithm; other algorithms need >= 32.
_DIGEST_HEX_LENGTHS = {"sha256": 64, "sha512": 128}


def _has_forbidden_chars(v: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in v)


def _has_control_chars(v: str) -> bool:
    # Tab/newline/etc. are control chars (ord < 0x20); a plain space is not.
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in v)


def _validate_registry(component: str, label: str) -> None:
    host, sep, port = component.partition(":")
    if sep and (not port.isdigit() or not 1 <= int(port) <= 65535):
        raise ValueError(f"{label} has an invalid registry port: {component!r}")
    if any(not _REGISTRY_LABEL_RE.fullmatch(part) for part in host.split(".")):
        raise ValueError(f"{label} has an invalid registry host: {component!r}")


def validate_image_ref(value: str) -> str:
    """Validate a container image reference: ``[registry/]name[:tag][@digest]``.

    Rejects anything a ``docker run`` argv could misparse — above all a
    leading ``-`` (flag injection) — plus whitespace/control characters and
    anything outside the Docker reference grammar. Repository components are
    lowercase per the distribution spec; the daemon rejects uppercase names
    anyway, so refusing them here fails earlier with a clearer error.
    """
    label = "image reference"
    v = value.strip()
    if not v:
        raise ValueError("image must be a non-empty container image reference")
    if v.startswith("-"):
        raise ValueError(f"{label} must not start with '-': {value!r}")
    if _has_forbidden_chars(v):
        raise ValueError(f"{label} must not contain whitespace or control characters: {value!r}")

    name_part = v
    if "@" in v:
        name_part, _, digest = v.partition("@")
        if "@" in digest:
            raise ValueError(f"{label} has multiple '@' separators: {value!r}")
        match = _IMAGE_DIGEST_RE.fullmatch(digest)
        if match is None:
            raise ValueError(f"{label} has an invalid digest: {value!r}")
        algo, hex_digest = match.groups()
        expected = _DIGEST_HEX_LENGTHS.get(algo.lower())
        if expected is not None and len(hex_digest) != expected:
            raise ValueError(f"{label} digest for {algo} must be {expected} hex chars: {value!r}")
        if expected is None and len(hex_digest) < 32:
            raise ValueError(f"{label} digest is too short: {value!r}")

    # A tag is a colon after the last slash; a colon before it belongs to a
    # registry port (``localhost:5000/y:1``).
    colon = name_part.rfind(":")
    if colon > name_part.rfind("/"):
        tag = name_part[colon + 1 :]
        name_part = name_part[:colon]
        if _IMAGE_TAG_RE.fullmatch(tag) is None:
            raise ValueError(f"{label} has an invalid tag: {value!r}")

    components = name_part.split("/")
    if any(not component for component in components):
        raise ValueError(f"{label} has an empty path component: {value!r}")
    first, rest = components[0], components[1:]
    if rest and ("." in first or ":" in first or first == "localhost"):
        _validate_registry(first, label)
        path_components = rest
    else:
        path_components = components
    if any(_IMAGE_COMPONENT_RE.fullmatch(c) is None for c in path_components):
        raise ValueError(f"{label} has an invalid repository component: {value!r}")
    return v


def validate_absolute_path(value: str, *, label: str) -> str:
    """Require an absolute POSIX path with no commas, whitespace, or controls.

    Commas would inject fields into ``--mount type=...,source=...,target=...``.
    """
    v = value.strip()
    if not v.startswith("/") or "," in v or _has_forbidden_chars(v):
        raise ValueError(
            f"{label} must be an absolute path without commas, whitespace or "
            f"control characters: {value!r}"
        )
    return v


def validate_host_path(value: str, *, label: str) -> str:
    """Like :func:`validate_absolute_path`, but a bind-mount source may also be
    a Windows drive path (``C:\\...``) when the daemon lives on a Windows host.

    Spaces are allowed here (unlike container targets / ``data_path``): the
    CLI is exec'd as an argv list, so a space cannot inject anything, and only
    a comma can inject fields into the ``--mount`` spec. Legitimate host paths
    frequently contain spaces (e.g. ``C:\\Users\\First Last\\...`` under a
    Windows profile). Commas and control characters (tab, newline, ...) are
    still rejected.
    """
    v = value.strip()
    if not (v.startswith("/") or _WINDOWS_DRIVE_RE.match(v)) or "," in v or _has_control_chars(v):
        raise ValueError(
            f"{label} must be an absolute path without commas or control characters: {value!r}"
        )
    return v


def validate_volume_name(value: str) -> str:
    """Require a Docker named-volume name (no separators, commas, or dashes
    in the leading position that a CLI could misparse)."""
    v = value.strip()
    if _VOLUME_NAME_RE.fullmatch(v) is None:
        raise ValueError(
            f"volume name must start with a letter or digit and contain only "
            f"letters, digits, '.', '_' or '-': {value!r}"
        )
    return v


PullPolicy = Literal["missing", "always", "never"]


def runs_in_container() -> bool:
    """Whether this gateway process itself runs inside a container.

    The gateway normally drives the host's container daemon through a bind-mounted
    socket ("docker/podman outside of container"). When that is the case the daemon
    resolves bind-mount and env-file paths in the *host's* filesystem, which is
    not the one this process can see - so host-only paths handed to ``run``
    do not exist as far as the daemon is concerned.

    Detection is intentionally filesystem/cgroup based: there is no environment
    override, because all application configuration comes from the database.
    """
    # Standard detection
    if Path("/.dockerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="replace")
        # Docker, Podman, containerd, Kubernetes (cgroup v1/v2)
        return any(x in cgroup for x in ("docker", "podman", "containerd", "kubepods"))
    except OSError:  # pragma: no cover - not Linux, or /proc unavailable
        return False


class ContainerMount(BaseModel):
    """A bind mount from the host into the MCP container."""

    host: str
    container: str
    ro: bool = False

    @field_validator("host")
    @classmethod
    def _host_valid(cls, v: str) -> str:
        return validate_host_path(v, label="mount host path")

    @field_validator("container")
    @classmethod
    def _container_valid(cls, v: str) -> str:
        return validate_absolute_path(v, label="mount container path")


class ContainerVolume(BaseModel):
    """A named volume mounted into the MCP container."""

    name: str
    container: str
    ro: bool = False

    @field_validator("name")
    @classmethod
    def _name_valid(cls, v: str) -> str:
        return validate_volume_name(v)

    @field_validator("container")
    @classmethod
    def _container_valid(cls, v: str) -> str:
        return validate_absolute_path(v, label="volume container path")


class HttpTarget(BaseModel):
    """Where an MCP container's HTTP MCP server listens.

    Only meaningful for the ``http`` transport. ``publish`` asks the runtime to
    bind the container port on the host loopback with an ephemeral host port,
    which is what a gateway running outside the container runtime needs in order
    to reach the container (host processes cannot resolve internal DNS).
    """

    container_port: int = Field(ge=1, le=65535)
    path: str = "/mcp"
    publish: bool = True
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("path")
    @classmethod
    def _path_valid(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("http path must not be empty")
        return v if v.startswith("/") else f"/{v}"


class ContainerConfig(BaseModel):
    """Dynamic launch spec for a single MCP container."""

    image: str
    tag: str = "latest"
    command: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    # Default is no network: a stdio MCP joins a network only when its
    # catalog entry explicitly opts into a tier (gateway or egress; see
    # ``entry_config``). The runtime argv builder also clamps legacy values
    # ("bridge"/"host"/...) from older snapshots to "none" for stdio
    # launches, and an HTTP launch keeps only the gateway tier (or "none").
    network: str = "none"
    # Isolate a stdio MCP from all networks (`docker run --network=none`).
    # Explicit opt-out; stdio already defaults to no network.
    disable_network: bool = False
    mounts: list[ContainerMount] = Field(default_factory=list)
    volumes: list[ContainerVolume] = Field(default_factory=list)
    user: str | None = None
    pull_policy: PullPolicy = "missing"
    http: HttpTarget | None = None

    @field_validator("image")
    @classmethod
    def _image_valid(cls, v: str) -> str:
        return validate_image_ref(v)

    @field_validator("network")
    @classmethod
    def _network_valid(cls, v: str) -> str:
        v = v.strip()
        if not v or any(ch.isspace() for ch in v):
            raise ValueError("network must be a non-empty network name")
        return v

    def image_ref(self) -> str:
        """Full ``image:tag`` reference, tolerating a tag already in ``image``."""
        if ":" in self.image:
            return self.image
        return f"{self.image}:{self.tag}"


class ContainerRuntimeError(Exception):
    """Base for container-runtime failures carrying a stable diagnostic code.

    ``code`` is the machine-readable diagnostic the manager records for the
    failed MCP. Concrete subclasses declare exactly one unique code; the
    classification ratchet in tests/static/test_runtime_errors.py fails when a
    new subclass is added without a manager mapping.
    """

    code: ClassVar[str] = "runtime_error"


class ImageNotAvailable(ContainerRuntimeError):
    """The image is missing locally and pulling is disallowed."""

    code = "image_not_found"


class ImagePullFailed(ContainerRuntimeError):
    """The image could not be pulled from the registry."""

    code = "image_pull_failed"


class ContainerStartFailed(ContainerRuntimeError):
    """The container could not be started (network creation or ``run -d``)."""

    code = "container_start_failed"


class McpEndpointNotReady(ContainerRuntimeError):
    """The container started, but its MCP endpoint never accepted connections."""

    code = "container_not_ready"


class ContainerRuntimeTimeout(ContainerRuntimeError):
    """A container-runtime CLI call exceeded its configured time budget."""

    code = "runtime_timeout"


@dataclass(frozen=True)
class ContainerStatus:
    name: str
    running: bool
    state: str
    exit_code: int | None = None
    error: str | None = None
    healthy: bool | None = None


class ContainerRuntime(Protocol):
    """Lifecycle operations for a single MCP container."""

    async def preflight(self, cfg: ContainerConfig) -> McpDiagnostic | None:
        """Runtime-level readiness check for launching ``cfg``.

        Returns a failing diagnostic, or ``None`` when the runtime is ready.
        """
        ...

    async def ensure_image(self, cfg: ContainerConfig) -> None:
        """Ensure the image exists locally, honoring ``pull_policy``."""
        ...

    def run_argv(self, cfg: ContainerConfig, name: str) -> list[str]:
        """Build the ``run -i`` argv used as the stdio child process."""
        ...

    async def start(self, cfg: ContainerConfig, name: str) -> list[Path]:
        """Start ``cfg`` detached (``run -d``) for the http transport.

        Returns the env-file paths created for this launch so the caller can
        clean up exactly those files. Raises :class:`ContainerStartFailed` if
        the container does not start; the runtime cleans up on that path.
        """
        ...

    async def ensure_network(self, name: str) -> None:
        """Create the user-defined network ``name`` if it does not exist.

        Built-in network modes are a no-op. The proxied-tier network is
        created internal so its runtime-created form matches the
        ``internal: true`` compose declaration (no NAT outside Docker).
        """
        ...

    async def published_port(self, name: str, container_port: int) -> int | None:
        """Return the host port bound to ``container_port``, or ``None``."""
        ...

    async def cleanup_env_files(self, paths: Iterable[Path] | None = None) -> None:
        """Delete any env files this runtime created for ``run``.

        Callers must invoke this once the container/process has been launched —
        the env file is only read during container creation. Pass the exact paths
        from :func:`env_file_paths` (or :meth:`start`); omitting the argument is
        reserved for shutdown and must never be used around a single launch.
        """
        ...

    async def remove(self, name: str) -> None:
        """Force-remove a container (no-op if it does not exist)."""
        ...

    async def remove_volume(self, name: str) -> None:
        """Force-remove a named volume (no-op if it does not exist)."""
        ...

    async def inspect(self, name: str) -> ContainerStatus | None:
        """Return the container state, or ``None`` if it does not exist."""
        ...

    async def list_containers(self, prefix: str) -> list[str]:
        """Return all container names starting with ``prefix`` (including stopped)."""
        ...

    async def logs(self, name: str, tail: int = 200) -> str:
        """Return the last ``tail`` lines of container stdout/stderr."""
        ...
