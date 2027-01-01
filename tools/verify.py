"""Run every CI check locally, in CI order, stopping at the first failure.

    python tools/verify.py

Each command below is copied verbatim from the matching run step in
.github/workflows/backend.yml and .github/workflows/frontend.yml;
tests/static/test_ci_parity.py fails when CI gains a step that is not
mirrored here (and when this list gains one CI does not have). Commands run
as argv lists with no shell, so the script behaves identically on Windows and
Linux.

The generic argv step runner, digest-pinned PostgreSQL container context and
compose image extraction come from the exact-pinned ``quoin_devtools.verify``
package. This file keeps the gateway-owned COMMANDS table, its
GATEWAY_TEST_DATABASE_URL environment variable and bootstrap message, the
compose.yaml digest-pinned image selection and the per-step database cleanup
wiring.

The migration-test step needs PostgreSQL. When GATEWAY_TEST_DATABASE_URL
is set it is used as-is (CI passes its service container). Otherwise this
script starts a throwaway postgres container -- digest-pinned to the same
image compose.yaml deploys -- on a Docker-assigned loopback port, waits
until it accepts connections, runs the tests against it, and always
removes the container afterwards. No Docker and no URL is a hard failure
with instructions, never a silent test skip. The e2e jobs in backend.yml are
not mirrored: they need ClickHouse and the Docker container runtime in
addition to Postgres. The dedicated backup-restore job is not mirrored either
because it needs matching-major PostgreSQL 19 client tools on PATH. Their
explicitly named steps are excluded from the CI parity check by
tests/static/test_ci_parity.py and pinned by tests/static/test_ci_integrity.py.

Entries are (name, command) or (name, cwd, command) where cwd is a path
relative to the repo root (the frontend steps run in web/, matching the
CI job defaults). The command string is always the last element of the
tuple, which is what the parity test extracts. The OSV job in
backend.yml has no run steps (it is a scanner action), so there is
nothing to mirror for it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from quoin_devtools.verify import (
    docker_available,
    parse_steps,
    postgres_database,
    read_postgres_image,
    run_step,
)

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
    ("Type check", "uv run mypy app"),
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
_TEST_DATABASE_USER = "gateway"
_TEST_DATABASE_NAME = "gateway_test"
_TEST_DATABASE_SCHEME = "postgresql+asyncpg"
_POSTGRES_CONTAINER_PREFIX = "gateway-test-postgres"
_EXAMPLE_DATABASE_URL = (
    f"{_TEST_DATABASE_SCHEME}://{_TEST_DATABASE_USER}:{_TEST_DATABASE_USER}"
    "@127.0.0.1:5433/gateway_test"
)

_NO_DATABASE_MESSAGE = (
    f"Cannot run the migration tests: {TEST_DATABASE_URL_ENV} is not set and Docker "
    "is not available.\n\n"
    "Start Docker (verify.py provisions a throwaway postgres container), "
    f"or set {TEST_DATABASE_URL_ENV} to an empty PostgreSQL database, for example:\n"
    f"  {_EXAMPLE_DATABASE_URL}"
)


def _echo(message: str) -> None:
    print(message, flush=True)


def _compose_postgres_image() -> str:
    try:
        return read_postgres_image(ROOT / "compose.yaml")
    except ValueError as error:
        raise RuntimeError("compose.yaml has no digest-pinned postgres image to reuse") from error


def main() -> int:
    if not os.environ.get(TEST_DATABASE_URL_ENV, "").strip() and not docker_available():
        print(_NO_DATABASE_MESSAGE, file=sys.stderr, flush=True)
        return 1

    for step in parse_steps(COMMANDS):
        if step.name == _TEST_STEP:
            try:
                # A configured URL is used as-is; the shared context ignores
                # the image argument and skips compose.yaml parsing.
                image = (
                    ""
                    if os.environ.get(TEST_DATABASE_URL_ENV, "").strip()
                    else _compose_postgres_image()
                )
                with postgres_database(
                    image,
                    user=_TEST_DATABASE_USER,
                    database=_TEST_DATABASE_NAME,
                    scheme=_TEST_DATABASE_SCHEME,
                    env_var=TEST_DATABASE_URL_ENV,
                    container_prefix=_POSTGRES_CONTAINER_PREFIX,
                    ready_timeout=_READY_TIMEOUT_SECONDS,
                    purpose="migration tests",
                    example_url=_EXAMPLE_DATABASE_URL,
                    echo=_echo,
                ) as database:
                    env = {**os.environ, TEST_DATABASE_URL_ENV: database.url}
                    result = run_step(step, root=ROOT, env=env, echo=_echo)
            except (RuntimeError, ValueError) as error:
                print(f"FAILED: {error}", file=sys.stderr, flush=True)
                return 1
        else:
            result = run_step(step, root=ROOT, echo=_echo)
        if not result.ok:
            return result.returncode
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
