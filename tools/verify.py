"""Run every CI check locally, in CI order, stopping at the first failure.

    python tools/verify.py

Each command below is copied verbatim from the matching run step in
.github/workflows/backend.yml and .github/workflows/frontend.yml;
tests/static/test_ci_parity.py fails when CI gains a step that is not
mirrored here (and when this list gains one CI does not have). Commands
run as argv lists via subprocess.run with no shell, so the script
behaves identically on Windows and Linux.

The migration-test step needs PostgreSQL. When GATEWAY_TEST_DATABASE_URL
is set it is used as-is (CI passes its service container). Otherwise this
script starts a throwaway postgres container -- digest-pinned to the same
image compose.yaml deploys -- on a Docker-assigned loopback port, waits
until it accepts connections, runs the tests against it, and always
removes the container afterwards. No Docker and no URL is a hard failure
with instructions, never a silent test skip. (The full e2e suite is not
mirrored: CI does not run it either -- it needs the Docker runtime and
ClickHouse in addition to Postgres.)

Entries are (name, command) or (name, cwd, command) where cwd is a path
relative to the repo root (the frontend steps run in web/, matching the
CI job defaults). The command string is always the last element of the
tuple, which is what the parity test extracts. The OSV job in
backend.yml has no run steps (it is a scanner action), so there is
nothing to mirror for it.
"""

from __future__ import annotations

import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (CI step name, run value verbatim) -- frontend entries add a cwd element
# between the name and the command.
COMMANDS: list[tuple[str, ...]] = [
    ("Lockfile is current", "uv lock --check"),
    ("Install (locked)", "uv sync --frozen"),
    ("Vulnerability scan (uv audit)", "uv audit"),
    (
        "Audit locked dependencies",
        "uv export --frozen --no-dev --no-emit-project --format requirements-txt --hashes "
        "-o requirements.lock\n"
        "uvx pip-audit==2.10.1 --require-hashes --disable-pip -r requirements.lock",
    ),
    ("Lint", "uv run ruff check ."),
    ("Format check", "uv run ruff format --check ."),
    ("Type check", "uv run mypy src"),
    ("Architecture checks", "uv run python scripts/check_architecture.py --all"),
    ("Static tests", "uv run pytest tests/static -q"),
    # The standalone Python client (clients/python, an independent uv project)
    # mirrors its backend.yml job command for command; its commands repeat the
    # root ones as strings but run in a different cwd.
    ("Client lockfile is current", "clients/python", "uv lock --check"),
    ("Client install (locked)", "clients/python", "uv sync --frozen --group dev"),
    ("Client lint", "clients/python", "uv run ruff check ."),
    ("Client format check", "clients/python", "uv run ruff format --check ."),
    ("Client type check", "clients/python", "uv run mypy src"),
    ("Client import contracts", "clients/python", "uv run lint-imports"),
    (
        "Client registry check",
        "clients/python",
        "uv run python -m mcp_gateway_client.registry --check",
    ),
    (
        "Client generated models are current",
        "clients/python",
        "uv run python scripts/generate_models.py --check",
    ),
    (
        "Client public API contract check",
        "clients/python",
        "uv run python scripts/check_openapi_contract.py",
    ),
    ("Client tests", "clients/python", "uv run pytest -q"),
    ("Client build", "clients/python", "uv build --no-sources"),
    ("Client wheel check", "clients/python", "uv run python scripts/check_wheel.py"),
    # The admin MCP is a separate stdio server in its own uv project (hub ADR
    # 0022); it depends on clients/python by path until the client is published.
    ("Admin MCP lockfile is current", "mcp/gateway-admin-mcp", "uv lock --check"),
    ("Admin MCP install (locked)", "mcp/gateway-admin-mcp", "uv sync --frozen --group dev"),
    ("Admin MCP lint", "mcp/gateway-admin-mcp", "uv run ruff check ."),
    ("Admin MCP format check", "mcp/gateway-admin-mcp", "uv run ruff format --check ."),
    ("Admin MCP type check", "mcp/gateway-admin-mcp", "uv run mypy src"),
    ("Admin MCP tests", "mcp/gateway-admin-mcp", "uv run pytest -q"),
    ("Admin MCP build", "mcp/gateway-admin-mcp", "uv build"),
    ("Migration tests", "uv run pytest tests/e2e/test_migrations.py -q"),
    ("Web install (locked)", "web", "pnpm install --frozen-lockfile"),
    ("Web typecheck", "web", "pnpm typecheck"),
    ("Web lint", "web", "pnpm lint"),
    ("Web test", "web", "pnpm test"),
    ("Web build", "web", "pnpm build"),
    ("Web bundle check", "web", "pnpm check:bundle"),
    ("Web API-surface check", "web", "pnpm check:api"),
    ("Web docs check", "web", "pnpm check:docs"),
    ("Web icon check", "web", "pnpm check:icons"),
    ("Web icon check (canonical)", "web", "pnpm check:icons:canonical"),
    ("Web icon-coverage check", "web", "pnpm check:icons:coverage"),
    ("Web resources check", "web", "pnpm check:resources"),
    ("Web routes check", "web", "pnpm check:routes"),
    ("Web token check", "web", "pnpm check:tokens"),
    ("Web contrast check", "web", "pnpm check:contrast"),
]

TEST_DATABASE_URL_ENV = "GATEWAY_TEST_DATABASE_URL"
_TEST_STEP = "Migration tests"
_READY_TIMEOUT_SECONDS = 90

_POSTGRES_IMAGE = re.compile(
    r"^\s*image:\s*(postgres:[\w.-]+@sha256:[0-9a-f]{64})\s*$",
    re.MULTILINE,
)

_NO_DATABASE_MESSAGE = (
    f"Cannot run the migration tests: {TEST_DATABASE_URL_ENV} is not set and Docker "
    "is not available.\n\n"
    "Start Docker (verify.py provisions a throwaway postgres container), "
    f"or set {TEST_DATABASE_URL_ENV} to an empty PostgreSQL database, for example:\n"
    "  postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test"
)


def _docker_command() -> str | None:
    return shutil.which("docker")


def _docker_available() -> bool:
    docker = _docker_command()
    if docker is None:
        return False
    result = subprocess.run([docker, "info"], capture_output=True)
    return result.returncode == 0


def _postgres_image() -> str:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    match = _POSTGRES_IMAGE.search(compose)
    if match is None:
        raise RuntimeError("compose.yaml has no digest-pinned postgres image to reuse")
    return match.group(1)


def _mapped_port(docker: str, container: str) -> int:
    for _ in range(20):
        result = subprocess.run(
            [docker, "port", container, "5432/tcp"], capture_output=True, text=True
        )
        mapping = result.stdout.strip().splitlines()
        if result.returncode == 0 and mapping:
            return int(mapping[-1].rsplit(":", 1)[1])
        time.sleep(0.25)
    raise RuntimeError(f"could not determine the host port of container {container}")


def _wait_until_ready(docker: str, container: str) -> None:
    deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        ready = subprocess.run(
            [docker, "exec", container, "pg_isready", "-U", "gateway", "-d", "gateway_test"],
            capture_output=True,
            text=True,
        )
        if ready.returncode == 0:
            return
        state = subprocess.run(
            [docker, "inspect", "--format", "{{.State.Running}}", container],
            capture_output=True,
            text=True,
        )
        if state.stdout.strip() != "true":
            logs = subprocess.run(
                [docker, "logs", "--tail", "30", container],
                capture_output=True,
                text=True,
            )
            raise RuntimeError(
                "the test database container exited before it was ready:\n"
                f"{logs.stdout}{logs.stderr}".strip()
            )
        time.sleep(0.5)
    raise RuntimeError(f"the test database did not become ready within {_READY_TIMEOUT_SECONDS}s")


@contextmanager
def _postgres_database() -> Iterator[str]:
    """Yield a Postgres URL, provisioning a throwaway container if needed."""
    configured = os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
    if configured:
        print(f"==> Test database: using {TEST_DATABASE_URL_ENV} from the environment", flush=True)
        yield configured
        return

    docker = _docker_command()
    if docker is None or not _docker_available():
        raise RuntimeError(_NO_DATABASE_MESSAGE)

    image = _postgres_image()
    container = f"gateway-test-postgres-{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(18)
    print(f"==> Test database: starting a throwaway {image}", flush=True)
    started = subprocess.run(
        [
            docker,
            "run",
            "--detach",
            "--rm",
            "--name",
            container,
            "--env",
            "POSTGRES_USER=gateway",
            "--env",
            f"POSTGRES_PASSWORD={password}",
            "--env",
            "POSTGRES_DB=gateway_test",
            "--publish",
            "127.0.0.1::5432",
            image,
        ],
        capture_output=True,
        text=True,
    )
    if started.returncode != 0:
        raise RuntimeError(
            f"could not start the test database container:\n{started.stderr.strip()}"
        )
    try:
        port = _mapped_port(docker, container)
        _wait_until_ready(docker, container)
        print(f"==> Test database: ready on 127.0.0.1:{port}", flush=True)
        yield f"postgresql+asyncpg://gateway:{password}@127.0.0.1:{port}/gateway_test"
    finally:
        print(f"==> Test database: removing container {container}", flush=True)
        subprocess.run([docker, "rm", "--force", container], capture_output=True)


def _run_step(
    name: str,
    command: str,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
) -> int:
    # Multi-line commands run one logical line at a time, stopping at the
    # first failure so a failing line cannot be masked by a later passing one.
    print(f"==> {name}", flush=True)
    for segment in [line.strip() for line in command.splitlines() if line.strip()]:
        argv = shlex.split(segment)
        # Resolve through PATH explicitly: on Windows the npm-global pnpm
        # is a pnpm.CMD shim that bare CreateProcess cannot find by name,
        # while the resolved .CMD path launches fine. The displayed
        # command stays verbatim.
        resolved = shutil.which(argv[0])
        if resolved is not None:
            argv[0] = resolved
        print(f"$ {segment}  (cwd={cwd})", flush=True)
        result = subprocess.run(argv, cwd=cwd, env=env)
        if result.returncode != 0:
            print(f"FAILED ({result.returncode}): {name}", file=sys.stderr, flush=True)
            return result.returncode
    return 0


def main() -> int:
    if not os.environ.get(TEST_DATABASE_URL_ENV, "").strip() and not _docker_available():
        print(_NO_DATABASE_MESSAGE, file=sys.stderr, flush=True)
        return 1

    for entry in COMMANDS:
        if len(entry) == 3:
            name, cwd, command = entry
            step_cwd = ROOT / cwd
        else:
            name, command = entry
            step_cwd = ROOT
        if name == _TEST_STEP:
            try:
                with _postgres_database() as url:
                    env = {**os.environ, TEST_DATABASE_URL_ENV: url}
                    code = _run_step(name, command, cwd=step_cwd, env=env)
            except RuntimeError as error:
                print(f"FAILED: {error}", file=sys.stderr, flush=True)
                return 1
        else:
            code = _run_step(name, command, cwd=step_cwd)
        if code != 0:
            return code
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
