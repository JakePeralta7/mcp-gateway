"""Shared types and protocol for container runtimes."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from mcp_gateway.mcps.diagnostics import McpDiagnostic

logger = logging.getLogger(__name__)

#: Built-in network modes. Anything else is treated as the name of a
#: user-defined network, which must exist (see ``ContainerRuntime.ensure_network``)
#: and is the only kind that provides DNS resolution between containers.
BUILTIN_NETWORKS = frozenset({"none", "bridge", "host"})


def env_file_paths(argv: Iterable[str]) -> list[Path]:
    """Return the env-file paths referenced by a built ``docker/podman run`` argv.

    Lets callers hand the exact files to :meth:`ContainerRuntime.cleanup_env_files`
    instead of clearing every pending file, which would race other MCPs whose
    ``run`` has not read its env file yet.
    """
    args = list(argv)
    return [
        Path(args[i + 1])
        for i, arg in enumerate(args[:-1])
        if arg == "--env-file"
    ]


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

    @field_validator("host", "container")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("mount paths must not be empty")
        return v


class ContainerVolume(BaseModel):
    """A named volume mounted into the MCP container."""

    name: str
    container: str
    ro: bool = False

    @field_validator("name", "container")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("volume paths must not be empty")
        return v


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
    # Default is no network: a stdio MCP gets egress only when its catalog
    # entry explicitly opts into the gateway network (see ``entry_config``).
    # The runtime argv builder also clamps legacy values ("bridge"/"host"/…)
    # from older snapshots to "none" for stdio launches.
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
        v = v.strip()
        if not v or any(ch.isspace() for ch in v):
            raise ValueError("image must be a non-empty container image reference")
        return v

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


class ImageNotAvailable(Exception):
    """The image is missing locally and pulling is disallowed."""


class ImagePullFailed(Exception):
    """The image could not be pulled from the registry."""


class ContainerStartFailed(Exception):
    """The container could not be started (network creation or ``run -d``)."""


class McpEndpointNotReady(Exception):
    """The container started, but its MCP endpoint never accepted connections."""


class ContainerRuntimeTimeout(Exception):
    """A container-runtime CLI call exceeded its configured time budget."""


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

        Built-in network modes are a no-op.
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