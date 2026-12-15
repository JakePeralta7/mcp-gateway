"""CLI container runtime implementation and its Docker profile.

Docker and Podman expose the same command-line interface, so the implementation
lives here once in :class:`CliContainerRuntime`; each backend only supplies a
:class:`RuntimeProfile` (binary name and diagnostic codes).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from mcp_gateway.config import settings
from mcp_gateway.mcps.diagnostics import McpDiagnostic
from mcp_gateway.mcps.env_scrub import scrub_gateway_env

from .base import (
    BUILTIN_NETWORKS,
    DEFAULT_EGRESS_NETWORK,
    DEFAULT_PROXIED_NETWORK,
    EGRESS_NETWORK_TIER,
    PROXIED_NETWORK_TIER,
    ContainerConfig,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ContainerStatus,
    HttpTarget,
    ImageNotAvailable,
    ImagePullFailed,
    env_file_paths,
    runs_in_container,
    validate_env_vars,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RuntimeProfile:
    """Backend-specific values for the shared CLI runtime."""

    binary: str
    missing_code: str
    socket_missing_code: str


class CliContainerRuntime:
    """Container runtime driven by a Docker-compatible CLI over a socket.

    When the gateway itself runs under Docker Compose (``compose_project`` is set
    or discoverable from this container's own labels), spawned MCP containers are
    labelled as members of the same compose project so ``compose ps`` shows them
    and ``compose down`` removes them.
    """

    PROFILE: ClassVar[RuntimeProfile]

    def __init__(
        self,
        binary: str | None = None,
        docker_socket: str | None = None,
        compose_project: str | None = None,
    ) -> None:
        self.binary = binary or self.PROFILE.binary
        self.docker_socket = docker_socket
        self._compose_project = compose_project or os.environ.get("COMPOSE_PROJECT_NAME")
        self._env_files: set[Path] = set()

    async def preflight(self, cfg: ContainerConfig) -> McpDiagnostic | None:
        if not shutil.which(self.binary):
            return McpDiagnostic(
                code=self.PROFILE.missing_code,
                message=f"{self.binary} CLI not found on PATH",
                phase="preflight",
                status="error",
                executable=self.binary,
            )
        if self.docker_socket:
            socket_path = self.docker_socket
            # Strip known prefixes to get the actual filesystem path. Network
            # endpoints (tcp://, http://, https://) are reached through the
            # CLI's DOCKER_HOST and have no on-disk path to validate.
            if not socket_path.startswith(("tcp://", "http://", "https://")):
                if socket_path.startswith("unix://"):
                    socket_path = socket_path[7:]
                elif socket_path.startswith("npipe://"):
                    socket_path = socket_path[8:]
                if not await asyncio.to_thread(Path(socket_path).exists):
                    return McpDiagnostic(
                        code=self.PROFILE.socket_missing_code,
                        message=f"{self.binary} socket not found at {self.docker_socket}",
                        phase="preflight",
                        status="error",
                        container={"socket": self.docker_socket},
                    )
        await self._ensure_compose_project()
        return None

    async def _ensure_compose_project(self) -> None:
        """Discover the compose project from this container's own labels."""
        if self._compose_project:
            return
        import socket

        hostname = socket.gethostname()
        if not hostname:
            return
        rc, out = await self._run(
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.project"}}',
            hostname,
        )
        if rc == 0 and out.strip():
            self._compose_project = out.strip()

    async def _run(self, *args: str) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=scrub_gateway_env(),
        )
        try:
            # A stalled CLI must never hold the manager's reconcile lock forever.
            # Only the subcommand is included in the error: argv may carry
            # `--env KEY=VALUE` when env-file delivery is unavailable.
            out, _ = await asyncio.wait_for(
                proc.communicate(), timeout=settings.docker_cli_timeout_seconds
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            subcommand = args[0] if args else ""
            raise ContainerRuntimeTimeout(
                f"{self.binary} {subcommand} timed out after "
                f"{settings.docker_cli_timeout_seconds:g}s"
            ) from None
        return int(proc.returncode or 0), out.decode(errors="replace")

    async def _image_present(self, ref: str) -> bool:
        rc, _ = await self._run("image", "inspect", ref)
        return rc == 0

    async def _pull(self, ref: str) -> None:
        rc, out = await self._run("pull", ref)
        if rc != 0:
            raise ImagePullFailed(f"{self.binary} pull {ref} failed: {out.strip()}")
        logger.info("pulled image %s", ref)

    async def ensure_image(self, cfg: ContainerConfig) -> None:
        ref = cfg.image_ref()
        if cfg.pull_policy == "always":
            await self._pull(ref)
            return
        if await self._image_present(ref):
            return
        if cfg.pull_policy == "never":
            raise ImageNotAvailable(f"image not present locally and pull is disabled: {ref}")
        await self._pull(ref)

    def run_argv(self, cfg: ContainerConfig, name: str) -> list[str]:
        """Build the stdio launch: ``run --rm -i`` with the container's stdio
        pipes left attached so the MCP session can drive it."""
        return self._common_argv(cfg, name, detached=False)

    def start_argv(self, cfg: ContainerConfig, name: str) -> list[str]:
        """Build the detached launch: ``run --rm -d`` with the MCP port published,
        for the http transport."""
        if cfg.http is None:
            raise ValueError("start_argv requires cfg.http to be set")
        return self._common_argv(cfg, name, detached=True, publish=cfg.http)

    @staticmethod
    def _launch_network(cfg: ContainerConfig) -> str:
        """Resolve the single ``--network`` value for a launch (T24 tiers).

        A stdio MCP joins its catalog tier only: the gateway network, the
        egress-tier network (by configured name or the ``egress`` keyword),
        the proxied-tier network (by configured name or the ``proxied``
        keyword, T24b), or no network. Everything else (``disable_network``,
        ``none``, and legacy snapshot values such as ``bridge``/``host``/
        custom names) launches with no network, so an old
        ``container_json`` snapshot can never widen into a tier it did not
        name (``none`` cannot become egress/proxied, gateway cannot become
        egress/proxied, egress cannot become proxied, and vice versa). HTTP
        MCPs keep only the gateway network (or an explicit ``none`` for
        published-port addressing) because the gateway must reach them; an
        HTTP snapshot naming an egress tier or a legacy network fails safe
        to ``none`` instead of widening onto the gateway tier.
        """
        if cfg.disable_network:
            return "none"
        gateway = (settings.mcp_gateway_network or "").strip()
        egress = (settings.mcp_egress_network or "").strip() or DEFAULT_EGRESS_NETWORK
        proxied = (settings.mcp_proxied_network or "").strip() or DEFAULT_PROXIED_NETWORK
        network = cfg.network.strip()
        if cfg.http is not None:
            if network == "none":
                return "none"
            if gateway and network == gateway:
                return gateway
            return "none"
        if network == PROXIED_NETWORK_TIER:
            return proxied
        if network == EGRESS_NETWORK_TIER:
            return egress
        if gateway and network == gateway:
            return gateway
        if egress and network == egress:
            return egress
        if proxied and network == proxied:
            return proxied
        return "none"

    @staticmethod
    def _assert_single_network(argv: list[str]) -> None:
        """Enforce T24a single-network attachment for a launch argv."""
        if argv.count("--network") != 1:
            raise ValueError(
                f"launch argv must carry exactly one --network flag, got {argv.count('--network')}"
            )

    def _common_argv(
        self,
        cfg: ContainerConfig,
        name: str,
        *,
        detached: bool,
        publish: HttpTarget | None = None,
    ) -> list[str]:
        argv = [
            self.binary,
            "run",
            "--rm",
        ]
        if detached:
            argv.append("-d")
        else:
            argv.append("-i")
        argv += [
            "--name",
            name,
            "--network",
            self._launch_network(cfg),
        ]
        if cfg.user:
            argv += ["--user", cfg.user]

        # Security: Add container resource limits to prevent DOS
        if settings.mcp_memory_limit_mb > 0:
            argv += ["--memory", f"{settings.mcp_memory_limit_mb}m"]
        if settings.mcp_cpus_limit > 0:
            argv += ["--cpus", str(settings.mcp_cpus_limit)]
        if settings.mcp_pids_limit > 0:
            argv += ["--pids-limit", str(settings.mcp_pids_limit)]
        argv += ["--stop-timeout", str(settings.mcp_container_stop_timeout_seconds)]

        # H4: Container hardening - drop capabilities, prevent privilege escalation,
        # add init process, and run with read-only root filesystem
        argv += [
            "--cap-drop=ALL",
            "--security-opt",
            "no-new-privileges",
            "--init",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/var/tmp",
        ]

        argv += self._env_argv(cfg.env)
        for mount in cfg.mounts:
            opts = f"type=bind,source={mount.host},target={mount.container}"
            if mount.ro:
                opts += ",readonly"
            argv += ["--mount", opts]
        for vol in cfg.volumes:
            opts = f"type=volume,source={vol.name},target={vol.container}"
            if vol.ro:
                opts += ",readonly"
            argv += ["--mount", opts]
        if self._compose_project:
            service = name.removeprefix("mcp-gw-") or name
            argv += [
                "--label",
                f"com.docker.compose.project={self._compose_project}",
                "--label",
                f"com.docker.compose.service={service}",
                "--label",
                "com.docker.compose.container-number=1",
            ]
        if publish is not None and publish.publish:
            # Empty host port: the CLI binds an ephemeral one, which the manager
            # reads back with ``published_port``. A fixed port would collide
            # across concurrently connected MCPs.
            argv += ["-p", f"127.0.0.1::{publish.container_port}"]
        # T24a: an MCP container joins exactly one tier network.
        self._assert_single_network(argv)
        argv.append(cfg.image_ref())
        if cfg.command:
            argv.extend(cfg.command)
        return argv

    def _env_argv(self, env: dict[str, str]) -> list[str]:
        """Return the args carrying the MCP's environment.

        Preferred delivery is a private temp file referenced by ``--env-file``,
        so that secrets (API tokens, service credentials) do not appear in the
        CLI's argv, where any local user can read them from the process list.
        ``${VAR}`` references are resolved here - the CLI does not expand them.

        That only works when the daemon shares this process's filesystem. Under
        docker-outside-of-Docker the daemon is the host's and cannot see our
        temp dir, so fall back to ``--env K=V``, as this gateway always did
        before. Override with ``mcp_env_delivery`` in Settings if the topology is
        unusual (e.g. a host directory bind-mounted into the gateway at the same
        path).

        M4: Environment variables are validated to prevent injection attacks.
        """
        from mcp_gateway.mcps.diagnostics import resolve_env

        resolved = resolve_env(env)
        if not resolved:
            return []
        # M4: Validate env vars to prevent injection attacks (newlines, NUL bytes)
        validate_env_vars(resolved)
        if not self._env_files_supported():
            argv = []
            for key, value in sorted(resolved.items()):
                argv += ["--env", f"{key}={value}"]
            return argv
        directory = self._env_file_dir()
        try:
            fd, raw_path = tempfile.mkstemp(
                prefix="mcp-gw-env-",
                suffix=".env",
                dir=str(directory) if directory is not None else None,
            )
        except OSError:  # pragma: no cover - fall back to argv on bad config
            logger.warning("Could not create MCP env file in %s", directory, exc_info=True)
            return [
                item
                for key, value in sorted(resolved.items())
                for item in ("--env", f"{key}={value}")
            ]
        path = Path(raw_path)
        try:
            # Set restrictive permissions on the fd before writing to avoid
            # a race where the file could be read with default permissions.
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                for key, value in sorted(resolved.items()):
                    fh.write(f"{key}={value}\n")
        except OSError:  # pragma: no cover - fall back to argv on chmod/write failure
            logger.warning("Could not write env file %s, falling back to argv", path, exc_info=True)
            try:
                os.close(fd)
            except OSError:
                pass
            path.unlink(missing_ok=True)
            return [
                item
                for key, value in sorted(resolved.items())
                for item in ("--env", f"{key}={value}")
            ]
        self._env_files.add(path)
        return ["--env-file", str(path)]

    def _env_file_dir(self) -> Path | None:
        """Return the configured shared env-file directory, creating it if needed."""
        raw = (settings.mcp_env_dir or "").strip()
        if not raw:
            return None
        path = Path(raw)
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            logger.warning("MCP env directory %s is unusable", path, exc_info=True)
            return None
        return path

    def _env_files_supported(self) -> bool:
        """Whether the daemon can read env files this process writes."""
        mode = (settings.mcp_env_delivery or "auto").strip().lower()
        if mode == "argv":
            return False
        if mode == "env_file":
            return True
        if self._env_file_dir() is not None:
            # A shared directory makes env files usable even under
            # docker-outside-of-Docker, which is what Compose ships.
            return True
        return not runs_in_container()

    async def cleanup_env_files(self, paths: Iterable[Path] | None = None) -> None:
        """Delete env files created by :meth:`run_argv` / :meth:`start_argv`.

        The CLI reads the file only while creating the container, so the caller
        can drop it as soon as the launch returns. Always pass the exact paths
        for the launch; omitting the argument is reserved for shutdown.
        """
        for path in list(self._env_files if paths is None else paths):
            self._env_files.discard(path)
            try:
                path.unlink()
            except OSError:  # pragma: no cover - best effort
                logger.debug("could not remove env file %s", path)

    async def start(self, cfg: ContainerConfig, name: str) -> list[Path]:
        argv = self.start_argv(cfg, name)
        paths = env_file_paths(argv)
        try:
            rc, out = await self._run(*argv[1:])
            if rc != 0:
                raise ContainerStartFailed(f"{self.binary} run failed for {name}: {out.strip()}")
        except BaseException:
            # A failed launch never reaches the caller's cleanup block.
            await self.cleanup_env_files(paths)
            raise
        return paths

    async def ensure_network(self, name: str) -> None:
        if name in BUILTIN_NETWORKS:
            return
        # A tier keyword resolves to its configured network name, mirroring
        # the connection path, so a direct keyword caller cannot create a
        # literally-named "egress"/"proxied" network.
        proxied = (settings.mcp_proxied_network or "").strip() or DEFAULT_PROXIED_NETWORK
        if name == PROXIED_NETWORK_TIER:
            name = proxied
        elif name == EGRESS_NETWORK_TIER:
            name = (settings.mcp_egress_network or "").strip() or DEFAULT_EGRESS_NETWORK
        rc, _ = await self._run("network", "inspect", name)
        if rc == 0:
            return
        # The proxied-tier network is internal (no NAT outside Docker):
        # a runtime-created network must match the compose declaration,
        # and Docker networks default to internal=false. The app is never
        # attached, so this only affects the proxied MCPs and the proxy.
        create_args = ["network", "create", name]
        if name == proxied:
            create_args = ["network", "create", "--internal", name]
        rc, out = await self._run(*create_args)
        if rc != 0:
            # A concurrent manager tick may have won the race; re-check before
            # treating it as a failure.
            rc, _ = await self._run("network", "inspect", name)
            if rc != 0:
                raise ContainerStartFailed(
                    f"{self.binary} network create {name} failed: {out.strip()}"
                )
        logger.info("created %s network %s", self.binary, name)

    async def published_port(self, name: str, container_port: int) -> int | None:
        rc, out = await self._run("port", name, f"{container_port}/tcp")
        if rc != 0:
            return None
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            # "127.0.0.1:49153" or the IPv6 form "[::1]:49153".
            raw_port = line.rsplit(":", 1)[-1].strip()
            if raw_port.isdigit():
                return int(raw_port)
        return None

    async def remove(self, name: str) -> None:
        await self._run("rm", "-f", name)

    async def remove_volume(self, name: str) -> None:
        await self._run("volume", "rm", "-f", name)

    async def inspect(self, name: str) -> ContainerStatus | None:
        rc, out = await self._run("inspect", name)
        if rc != 0:
            return None
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, list) or not data:
            return None
        state = data[0].get("State", {})
        health = state.get("Health", {})
        health_status = str(health.get("Status", "")).lower() if health else ""
        return ContainerStatus(
            name=name,
            running=bool(state.get("Running")),
            state=str(state.get("Status", "unknown")),
            exit_code=state.get("ExitCode"),
            error=state.get("Error"),
            healthy=(health_status == "healthy") if health_status else None,
        )

    async def logs(self, name: str, tail: int = 200) -> str:
        rc, out = await self._run("logs", "--tail", str(tail), name)
        return out if rc == 0 else ""

    async def list_containers(self, prefix: str) -> list[str]:
        # A name filter is anchored to avoid matching labels or image names.
        rc, out = await self._run(
            "ps", "-a", "--filter", f"name=^{prefix}", "--format", "{{.Names}}"
        )
        if rc != 0:
            return []
        return [line.strip() for line in out.splitlines() if line.strip()]


class DockerContainerRuntime(CliContainerRuntime):
    """Container runtime backed by the docker CLI over a mounted socket."""

    PROFILE = RuntimeProfile(
        binary="docker",
        missing_code="missing_docker",
        socket_missing_code="docker_socket_missing",
    )
