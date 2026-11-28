"""Factory for creating container runtime instances."""

from __future__ import annotations

import logging
import os
import shutil
from typing import TYPE_CHECKING

from mcp_gateway.config import settings

if TYPE_CHECKING:
    from .base import ContainerRuntime

logger = logging.getLogger(__name__)

# Module-level singleton runtime instance
_runtime: ContainerRuntime | None = None


def create_runtime(
    *,
    binary: str | None = None,
    docker_socket: str | None = None,
    compose_project: str | None = None,
    runtime_type: str | None = None,
) -> ContainerRuntime:
    """Create a container runtime instance.

    Args:
        binary: CLI binary name (docker/podman). Defaults based on runtime_type.
        docker_socket: Socket path/URL for the daemon. Defaults to Docker's
            own ``DOCKER_HOST``, then the DB-backed ``docker_socket`` setting.
        compose_project: Docker/Podman compose project name.
        runtime_type: "docker" | "podman" | "auto". Defaults to
            the DB-backed ``container_runtime`` setting.

    Returns:
        A ContainerRuntime implementation (DockerContainerRuntime or PodmanContainerRuntime).
    """
    from .docker import DockerContainerRuntime
    from .podman import PodmanContainerRuntime

    rt_type = (runtime_type or settings.container_runtime or "auto").strip().lower()

    if rt_type == "auto":
        # Auto-detect: prefer docker if available, then podman
        if shutil.which("docker"):
            rt_type = "docker"
        elif shutil.which("podman"):
            rt_type = "podman"
        else:
            rt_type = "docker"  # Default to docker, will fail at preflight if not found

    if rt_type == "docker":
        bin_name = binary or "docker"
        sock = docker_socket or os.environ.get("DOCKER_HOST") or settings.docker_socket
        return DockerContainerRuntime(
            binary=bin_name,
            docker_socket=sock,
            compose_project=compose_project,
        )
    elif rt_type == "podman":
        bin_name = binary or "podman"
        # Default Podman socket for rootless: $XDG_RUNTIME_DIR/podman/podman.sock
        # But we use docker_socket setting for DOCKER_HOST compatibility
        sock = docker_socket or os.environ.get("DOCKER_HOST") or settings.docker_socket
        return PodmanContainerRuntime(
            binary=bin_name,
            docker_socket=sock,
            compose_project=compose_project,
        )
    else:
        raise ValueError(
            f"Unknown container runtime: {rt_type!r}. "
            "Use 'docker', 'podman', or 'auto'."
        )


def get_runtime() -> ContainerRuntime:
    """Get or create the global container runtime instance.

    Uses the DB-backed ``container_runtime`` setting (docker|podman|auto).
    """
    global _runtime
    if _runtime is None:
        _runtime = create_runtime()
        logger.info("Created container runtime: %s", type(_runtime).__name__)
    return _runtime


def set_runtime(runtime: ContainerRuntime | None) -> None:
    """Set the global container runtime instance (for testing)."""
    global _runtime
    _runtime = runtime