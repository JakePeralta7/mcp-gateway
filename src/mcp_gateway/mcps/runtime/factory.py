"""Factory for creating container runtime instances."""

from __future__ import annotations

import logging
import os
from importlib import import_module
from typing import TYPE_CHECKING

from mcp_gateway.config import settings
from mcp_gateway.mcps.runtime.registry import adapter_class_path, resolve_runtime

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
    rt_type = resolve_runtime(runtime_type or settings.container_runtime or "auto")
    class_path = adapter_class_path(rt_type)
    module_name, _, class_name = class_path.rpartition(".")
    runtime_class = getattr(import_module(module_name), class_name)

    bin_name = binary or rt_type
    # Podman uses the same DOCKER_HOST/socket setting for daemon compatibility.
    sock = docker_socket or os.environ.get("DOCKER_HOST") or settings.docker_socket
    return runtime_class(
        binary=bin_name,
        docker_socket=sock,
        compose_project=compose_project,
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
