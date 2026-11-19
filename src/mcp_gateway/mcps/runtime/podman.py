"""Podman container runtime profile.

Podman is a daemonless, rootless container engine that is CLI-compatible with
Docker, so it reuses :class:`~mcp_gateway.mcps.runtime.docker.CliContainerRuntime`
and only supplies its binary name and diagnostic codes.
"""

from __future__ import annotations

from .docker import CliContainerRuntime, RuntimeProfile


class PodmanContainerRuntime(CliContainerRuntime):
    """Container runtime backed by the podman CLI.

    Podman is daemonless and rootless by default; its CLI accepts the same
    arguments as Docker. When the gateway runs in a container with the Podman
    socket mounted, it can drive the host's Podman via ``DOCKER_HOST``.
    """

    PROFILE = RuntimeProfile(
        binary="podman",
        missing_code="missing_podman",
        socket_missing_code="podman_socket_missing",
    )
