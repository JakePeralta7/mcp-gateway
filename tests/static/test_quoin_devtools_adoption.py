"""Adoption contract for shared ``quoin-devtools`` dev/CI tooling.

The gateway keeps host-owned configuration (repo-root-anchored migration-lint
paths, exemption discovery, its COMMANDS table and CI job/required-gate/
mutation checks, service-free router composition, public allowlist/path map,
test fixtures/isolation and client generator/contract policies); the generic
AST rules, waivers/exemptions, CLI, workflow parsing, parity comparison, argv
step runner, digest-pinned PostgreSQL container context, test database
URL/destructive-name guard, SQL identifier quoting, OpenAPI
rendering/iteration/freshness/pruning/validation and client
codegen/contract/distribution helpers come from the exact-pinned package.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from quoin_devtools import migration_lint as shared_migration_lint
from quoin_devtools import openapi as shared_openapi
from quoin_devtools import pytest_helpers as shared_pytest_helpers
from quoin_devtools import testing as shared_testing
from quoin_devtools import verify as shared_verify
from quoin_devtools import versioning as shared_versioning

import scripts.export_openapi as gateway_export_openapi
import scripts.export_public_api as gateway_export_public_api
import scripts.migration_lint as gateway_migration_lint
from tools import bump_version as gateway_bump_version

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_LINT_SCRIPT = ROOT / "scripts" / "migration_lint.py"
EXPORT_OPENAPI_SCRIPT = ROOT / "scripts" / "export_openapi.py"
EXPORT_PUBLIC_API_SCRIPT = ROOT / "scripts" / "export_public_api.py"
CI_PARITY_TEST = ROOT / "tests" / "static" / "test_ci_parity.py"
VERIFY_SCRIPT = ROOT / "tools" / "verify.py"
BUMP_VERSION_SCRIPT = ROOT / "tools" / "bump_version.py"
E2E_CONFTEST = ROOT / "tests" / "e2e" / "conftest.py"
BACKUP_TEST = ROOT / "tests" / "static" / "test_backup.py"


def test_quoin_devtools_dev_pin_and_pypi_lock() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dev_dependencies = project["dependency-groups"]["dev"]
    quoin = [
        dependency
        for dependency in dev_dependencies
        if dependency.lower().replace("_", "-").startswith("quoin-devtools")
    ]
    assert quoin == ["quoin-devtools==0.1.0"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = [entry for entry in lock["package"] if entry["name"] == "quoin-devtools"]
    assert len(packages) == 1
    package = packages[0]
    assert package["version"] == "0.1.0"
    assert package["source"] == {"registry": "https://pypi.org/simple"}
    assert package.get("dependencies", []) == []
    assert package["wheels"], "uv.lock carries no hashed wheel for quoin-devtools"


def test_testing_and_pytest_helpers_are_available_from_package() -> None:
    assert issubclass(shared_testing.DestructiveDatabaseError, ValueError)
    for name in (
        "normalize_postgres_url",
        "database_name_from_url",
        "destructive_database_allowed",
        "ensure_destructive_database_name",
        "ensure_destructive_database_url",
        "quote_identifier",
        "truncate_sql",
    ):
        assert callable(getattr(shared_testing, name)), name
    for name in (
        "require_test_database_url",
        "require_destructive_database_url",
        "destructive_database_guard",
        "database_name",
    ):
        assert callable(getattr(shared_pytest_helpers, name)), name


def test_e2e_conftest_delegates_database_guard_and_quoting_to_package() -> None:
    source = E2E_CONFTEST.read_text(encoding="utf-8")
    assert "from quoin_devtools.pytest_helpers import require_destructive_database_url" in source
    assert "require_destructive_database_url(" in source
    assert "from quoin_devtools.testing import" in source
    assert "ensure_destructive_database_name(" in source
    assert "quote_identifier(" in source
    for duplicate in (
        "def _destructive_database_allowed",
        "def normalize_postgres_url",
        "def quote_identifier",
        "def truncate_sql",
        'DROP TYPE IF EXISTS "{name}"',
        'CREATE TYPE "{name}"',
        "_TEST_DB_URL = os.environ.get(",
    ):
        assert duplicate not in source, duplicate


def test_e2e_conftest_keeps_gateway_env_names_fixtures_and_reset() -> None:
    source = E2E_CONFTEST.read_text(encoding="utf-8")
    assert 'TEST_DATABASE_URL_ENV = "GATEWAY_TEST_DATABASE_URL"' in source
    assert 'DESTRUCTIVE_OVERRIDE_ENV = "GATEWAY_TEST_ALLOW_DESTRUCTIVE"' in source
    assert (
        'DEFAULT_TEST_DATABASE_URL = "postgresql+asyncpg://gateway:gateway'
        '@127.0.0.1:5433/gateway_test"' in source
    )
    assert 'match="endswith"' in source
    for host_owned in (
        'os.environ["MCP_GATEWAY_DATABASE_URL"] = _TEST_DB_URL',
        'os.environ["MCP_GATEWAY_MASTER_KEY"] = "RzD6XYYH0BvBjQQcgsXJnUtRkQ3hYw1pwR2B2fKeKg4="',
        'await conn.execute(text("SELECT current_database()"))',
        "_ensure_disposable_database_name(database_name)",
        "await conn.run_sync(models.Base.metadata.drop_all)",
        "TRUNCATE TABLE audit_logs",
        "def _reset_db(",
        "def _reset_clickhouse(",
        "def fresh_db(",
        "def app(",
        "def client(",
        "def runtime_config(",
        "def make_agent_stack(",
        "def bootstrap_and_login(",
        "class McpClient:",
    ):
        assert host_owned in source, host_owned


def test_backup_real_pg_helper_uses_package_guard_normalization_and_quoter() -> None:
    source = BACKUP_TEST.read_text(encoding="utf-8")
    assert "from quoin_devtools.pytest_helpers import destructive_database_guard" in source
    assert "from quoin_devtools.testing import normalize_postgres_url, quote_identifier" in source
    assert '_TEST_DATABASE_URL_ENV = "GATEWAY_TEST_DATABASE_URL"' in source
    assert '_TEST_ALLOW_DESTRUCTIVE_ENV = "GATEWAY_TEST_ALLOW_DESTRUCTIVE"' in source
    assert "quote_identifier(src_db)" in source
    assert "quote_identifier(dst_db)" in source
    for duplicate in (
        'await conn.execute(text(f"CREATE DATABASE {src_db}"))',
        'await conn.execute(text(f"DROP DATABASE IF EXISTS {src_db} WITH (FORCE)"))',
        'if "+psycopg" in url.drivername:',
    ):
        assert duplicate not in source, duplicate


_E2E_GUARD_ENV_KEYS = frozenset({"GATEWAY_TEST_DATABASE_URL", "GATEWAY_TEST_ALLOW_DESTRUCTIVE"})
_E2E_GUARD_SCRIPT = (
    "from urllib.parse import urlsplit\n"
    "import tests.e2e.conftest as conftest\n"
    "parts = urlsplit(conftest._TEST_DB_URL)\n"
    "print(parts.scheme, parts.path.lstrip('/'))\n"
)
_E2E_LIVE_GUARD_SCRIPT = (
    "import sys\n"
    "import pytest\n"
    "import tests.e2e.conftest as conftest\n"
    "try:\n"
    "    conftest._ensure_disposable_database_name(sys.argv[1])\n"
    "except pytest.UsageError as error:\n"
    "    print('rejected', error)\n"
    "else:\n"
    "    print('allowed')\n"
)


def _run_e2e_conftest(
    script: str,
    *args: str,
    url: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key not in _E2E_GUARD_ENV_KEYS}
    if url is not None:
        env["GATEWAY_TEST_DATABASE_URL"] = url
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _guarded_e2e_target(url: str | None, *, extra_env: dict[str, str] | None = None) -> str:
    result = _run_e2e_conftest(_E2E_GUARD_SCRIPT, url=url, extra_env=extra_env)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (None, "postgresql+asyncpg gateway_test"),
        (
            "postgresql+asyncpg://guard:test-only-password@127.0.0.1:5432/gateway_test",
            "postgresql+asyncpg gateway_test",
        ),
        (
            "postgres://guard:test-only-password@127.0.0.1:5432/gateway_test",
            "postgresql+asyncpg gateway_test",
        ),
        (
            " postgresql+psycopg://guard:test-only-password@127.0.0.1:5432/gateway_test ",
            "postgresql+asyncpg gateway_test",
        ),
    ],
)
def test_e2e_conftest_guard_normalizes_and_accepts_disposable_urls(
    url: str | None, expected: str
) -> None:
    assert _guarded_e2e_target(url) == expected


@pytest.mark.parametrize("url", ["", "   "])
def test_e2e_conftest_guard_fails_closed_on_empty_test_database_url(url: str) -> None:
    result = _run_e2e_conftest(_E2E_GUARD_SCRIPT, url=url)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "GATEWAY_TEST_DATABASE_URL is not set" in combined
    assert "ends in _test" in combined


@pytest.mark.parametrize("name", ["gateway", "gateway_prod", "gateway_test_backup", "production"])
def test_e2e_conftest_guard_rejects_non_disposable_database(name: str) -> None:
    result = _run_e2e_conftest(
        _E2E_GUARD_SCRIPT,
        url=f"postgresql://guard:super-secret-password@127.0.0.1:5432/{name}",
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "Refusing destructive test fixtures" in combined
    assert name in combined
    assert "ends with '_test'" in combined
    assert "GATEWAY_TEST_ALLOW_DESTRUCTIVE=1" in combined
    assert "super-secret-password" not in combined
    assert "guard:" not in combined


def test_e2e_conftest_guard_requires_exact_override_acknowledgement() -> None:
    url = "postgresql://guard:test-only-password@127.0.0.1:5432/gateway_custom"
    for value in ("", "0", "true", "yes", "2"):
        result = _run_e2e_conftest(
            _E2E_GUARD_SCRIPT,
            url=url,
            extra_env={"GATEWAY_TEST_ALLOW_DESTRUCTIVE": value},
        )
        assert result.returncode != 0, value
        assert "Refusing destructive test fixtures" in result.stdout + result.stderr

    overridden = _run_e2e_conftest(
        _E2E_GUARD_SCRIPT,
        url=url,
        extra_env={"GATEWAY_TEST_ALLOW_DESTRUCTIVE": "1"},
    )
    assert overridden.returncode == 0, overridden.stderr
    assert overridden.stdout.strip() == "postgresql+asyncpg gateway_custom"


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (
            "mysql://guard:super-secret-password@127.0.0.1:3306/gateway_test",
            "must be a PostgreSQL URL",
        ),
        ("not-a-postgres-url-super-secret-password", "is not a PostgreSQL URL"),
    ],
)
def test_e2e_conftest_guard_rejects_non_postgres_urls_without_echoing_credentials(
    url: str, message: str
) -> None:
    for extra_env in ({}, {"GATEWAY_TEST_ALLOW_DESTRUCTIVE": "1"}):
        result = _run_e2e_conftest(_E2E_GUARD_SCRIPT, url=url, extra_env=extra_env)
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert message in combined
        assert "super-secret-password" not in combined
        assert "guard:" not in combined


def test_e2e_live_database_name_guard_rejects_non_disposable_names() -> None:
    for name in ("gateway", "gateway_prod", "gateway_test_backup"):
        rejected = _run_e2e_conftest(_E2E_LIVE_GUARD_SCRIPT, name)
        assert rejected.returncode == 0, rejected.stderr
        assert rejected.stdout.startswith("rejected"), name
        assert "Refusing destructive test fixtures" in rejected.stdout

    allowed = _run_e2e_conftest(_E2E_LIVE_GUARD_SCRIPT, "gateway_test")
    assert allowed.returncode == 0, allowed.stderr
    assert allowed.stdout.strip() == "allowed"

    overridden = _run_e2e_conftest(
        _E2E_LIVE_GUARD_SCRIPT,
        "gateway_custom",
        extra_env={"GATEWAY_TEST_ALLOW_DESTRUCTIVE": "1"},
    )
    assert overridden.returncode == 0, overridden.stderr
    assert overridden.stdout.strip() == "allowed"


def test_migration_lint_script_delegates_to_shared_package() -> None:
    source = MIGRATION_LINT_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.migration_lint import" in source
    assert gateway_migration_lint.LintIssue is shared_migration_lint.LintIssue
    assert gateway_migration_lint.lint_directory is shared_migration_lint.lint_directory
    assert gateway_migration_lint.lint_revision_source is shared_migration_lint.lint_revision_source
    assert gateway_migration_lint.lint_repository is shared_migration_lint.lint_repository
    assert gateway_migration_lint.RULES == shared_migration_lint.RULES
    for duplicate in (
        "def lint_revision_source",
        "def lint_directory",
        "def _call_violations",
        "RULES: dict[str, str] = {",
    ):
        assert duplicate not in source, duplicate


def test_migration_lint_keeps_gateway_repo_path_config() -> None:
    config = gateway_migration_lint.GATEWAY_CONFIG
    assert config.repo_root == ROOT
    assert config.resolved_versions_dir == ROOT / "alembic" / "versions"
    assert config.resolved_exemptions_path is None
    assert config.exemptions_filename == "migration_lint_exemptions.toml"
    assert (
        config.resolved_versions_dir.parent / config.exemptions_filename
        == ROOT / "alembic" / "migration_lint_exemptions.toml"
    )


def test_migration_lint_cli_keeps_repo_default_and_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert gateway_migration_lint.main([]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"migration-lint: OK ({ROOT / 'alembic' / 'versions'})\n"
    assert captured.err == ""

    assert gateway_migration_lint.main([str(tmp_path / "missing")]) == 2
    error = capsys.readouterr()
    assert error.out == ""
    assert "migration-lint: Alembic versions directory not found" in error.err

    # Explicit relative paths resolve against the process cwd and keep the
    # pre-migration relative output form.
    monkeypatch.chdir(ROOT)
    assert gateway_migration_lint.main(["alembic/versions"]) == 0
    relative = capsys.readouterr()
    assert relative.out == "migration-lint: OK (alembic/versions)\n"
    assert relative.err == ""

    monkeypatch.chdir(tmp_path)
    assert gateway_migration_lint.main(["alembic/versions"]) == 2
    missing_relative = capsys.readouterr()
    assert missing_relative.out == ""
    assert "migration-lint: Alembic versions directory not found: alembic/versions" in (
        missing_relative.err
    )


def _write_repo(root: Path, body: str = '    op.drop_column("agents", "legacy")\n') -> Path:
    versions = root / "alembic" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / "0001_test.py").write_text(
        "from __future__ import annotations\n\n"
        "from alembic import op\n\n"
        'revision = "0001"\n'
        "down_revision = None\n\n\n"
        "def upgrade() -> None:\n" + body,
        encoding="utf-8",
    )
    return versions


def test_migration_lint_cli_honors_explicit_repo_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing-repo"
    assert gateway_migration_lint.main(["--repo-root", str(missing)]) == 2
    error = capsys.readouterr()
    assert error.out == ""
    assert "migration-lint: Alembic versions directory not found" in error.err
    assert str(missing / "alembic" / "versions") in error.err

    assert gateway_migration_lint.main([f"--repo-root={missing}"]) == 2
    equals_form = capsys.readouterr()
    assert equals_form.out == ""
    assert str(missing / "alembic" / "versions") in equals_form.err

    # Shared argparse accepts unambiguous long-option abbreviations; --repo
    # must not fall through to the gateway's repo-root default (false green).
    assert gateway_migration_lint.main(["--repo", str(missing)]) == 2
    abbreviated_missing = capsys.readouterr()
    assert abbreviated_missing.out == ""
    assert str(missing / "alembic" / "versions") in abbreviated_missing.err

    assert gateway_migration_lint.main([f"--repo={missing}"]) == 2
    abbreviated_equals = capsys.readouterr()
    assert abbreviated_equals.out == ""
    assert str(missing / "alembic" / "versions") in abbreviated_equals.err

    repo = tmp_path / "repo"
    versions = _write_repo(repo)
    assert gateway_migration_lint.main(["--repo-root", str(repo)]) == 1
    violation = capsys.readouterr()
    assert "MIG001" in violation.out
    assert "migration-lint: 1 issue(s) found" in violation.err

    assert gateway_migration_lint.main(["--repo", str(repo)]) == 1
    abbreviated_violation = capsys.readouterr()
    assert "MIG001" in abbreviated_violation.out
    assert "migration-lint: 1 issue(s) found" in abbreviated_violation.err

    assert gateway_migration_lint.main(["--repo-root", str(repo), "alembic/versions"]) == 1
    relative_versions = capsys.readouterr()
    assert "MIG001" in relative_versions.out
    assert f"{versions / '0001_test.py'}:10:" in relative_versions.out

    # Relative --exemptions resolves against the caller-supplied repo root.
    (repo / "custom_exemptions.toml").write_text(
        "[[exemptions]]\n"
        'file = "0001_test.py"\n'
        'rule = "MIG001"\n'
        'reason = "tmp repo fixture simulating a shipped revision"\n',
        encoding="utf-8",
    )
    assert (
        gateway_migration_lint.main(
            ["--repo-root", str(repo), "--exemptions", "custom_exemptions.toml"]
        )
        == 0
    )
    fixed = capsys.readouterr()
    assert fixed.out == f"migration-lint: OK ({versions})\n"
    assert fixed.err == ""

    assert (
        gateway_migration_lint.main(["--repo", str(repo), "--exemptions", "custom_exemptions.toml"])
        == 0
    )
    abbreviated_fixed = capsys.readouterr()
    assert abbreviated_fixed.out == f"migration-lint: OK ({versions})\n"
    assert abbreviated_fixed.err == ""


def test_migration_lint_repo_root_detection_matches_argparse_semantics() -> None:
    assert gateway_migration_lint._has_repo_root(["--repo-root", "repo"])
    assert gateway_migration_lint._has_repo_root(["--repo", "repo"])
    assert gateway_migration_lint._has_repo_root(["--rep", "repo"])
    assert gateway_migration_lint._has_repo_root(["--r", "repo"])
    assert gateway_migration_lint._has_repo_root(["--repo=repo"])
    assert not gateway_migration_lint._has_repo_root(["--", "--repo", "repo"])
    assert not gateway_migration_lint._has_repo_root(["--repo-rootx", "repo"])
    assert not gateway_migration_lint._has_repo_root(["alembic/versions"])


def test_migration_lint_cli_rejects_bad_exemption_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "bad-registry-repo"
    _write_repo(repo, "    pass\n")

    assert (
        gateway_migration_lint.main(
            ["--repo-root", str(repo), "--exemptions", "missing_exemptions.toml"]
        )
        == 1
    )
    missing = capsys.readouterr()
    assert "EXEMPTION" in missing.out
    assert "could not read exemption registry" in missing.out
    assert "migration-lint: 1 issue(s) found" in missing.err

    (repo / "malformed_exemptions.toml").write_text("[[exemptions]\n", encoding="utf-8")
    assert (
        gateway_migration_lint.main(
            ["--repo-root", str(repo), "--exemptions", "malformed_exemptions.toml"]
        )
        == 1
    )
    malformed = capsys.readouterr()
    assert "EXEMPTION" in malformed.out
    assert "malformed exemption registry TOML" in malformed.out
    assert "migration-lint: 1 issue(s) found" in malformed.err


def test_migration_lint_cli_auto_discovers_exemption_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "auto-exemption-repo"
    versions = _write_repo(repo)
    assert gateway_migration_lint.main(["--repo-root", str(repo)]) == 1
    assert "MIG001" in capsys.readouterr().out

    (repo / "alembic" / "migration_lint_exemptions.toml").write_text(
        "[[exemptions]]\n"
        'file = "0001_test.py"\n'
        'rule = "MIG001"\n'
        'reason = "tmp repo fixture simulating a shipped revision"\n',
        encoding="utf-8",
    )
    assert gateway_migration_lint.main(["--repo-root", str(repo)]) == 0
    fixed = capsys.readouterr()
    assert fixed.out == f"migration-lint: OK ({versions})\n"
    assert fixed.err == ""


def test_ci_parity_tests_delegate_generic_parsing_to_package() -> None:
    source = CI_PARITY_TEST.read_text(encoding="utf-8")
    assert "from quoin_devtools.ci_parity import" in source
    for duplicate in (
        "def _run_commands",
        "def _verify_commands",
        "def _block_scalar",
        "_RUN_LINE =",
        "def _normalize(",
    ):
        assert duplicate not in source, duplicate


def _verify_tree() -> ast.Module:
    return ast.parse(VERIFY_SCRIPT.read_text(encoding="utf-8"), filename="tools/verify.py")


def _imported_verify_symbols(tree: ast.Module) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "quoin_devtools.verify":
            symbols.update(alias.name for alias in node.names)
    return symbols


def test_verify_script_delegates_generic_helpers_to_shared_package() -> None:
    assert {
        "docker_available",
        "parse_steps",
        "postgres_database",
        "read_postgres_image",
        "run_step",
    } <= _imported_verify_symbols(_verify_tree())


def test_verify_script_does_not_redefine_shared_helpers() -> None:
    tree = _verify_tree()
    defined = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert not (
        defined
        & {
            "_docker_command",
            "_docker_available",
            "_mapped_port",
            "_postgres_database",
            "_postgres_image",
            "_run_step",
            "_wait_until_ready",
        }
    )
    assert {"_compose_postgres_image", "main"} <= defined
    source = VERIFY_SCRIPT.read_text(encoding="utf-8")
    assert "_POSTGRES_IMAGE" not in source


def test_verify_script_keeps_gateway_commands_and_database_env() -> None:
    import tools.verify as gateway_verify

    assert gateway_verify.TEST_DATABASE_URL_ENV == "GATEWAY_TEST_DATABASE_URL"
    assert gateway_verify.ROOT == ROOT
    steps = shared_verify.parse_steps(gateway_verify.COMMANDS)
    assert steps
    migration = next(step for step in steps if step.name == "Migration tests")
    assert migration.command == "uv run pytest tests/e2e/test_migrations.py -q"
    assert shared_verify.read_postgres_image(ROOT / "compose.yaml") == (
        gateway_verify._compose_postgres_image()
    )


def test_bump_version_script_delegates_generic_versioning_to_package() -> None:
    source = BUMP_VERSION_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.versioning import" in source
    for symbol in (
        "VersionChange",
        "VersionTarget",
        "bump_version",
        "canonical_pep440",
        "check_versions",
        "increment_version",
        "init_version_target",
        "package_json_target",
        "pyproject_target",
        "read_version",
        "resolve_bump_spec",
    ):
        assert symbol in source, symbol
    assert gateway_bump_version.VersionChange is shared_versioning.VersionChange
    assert gateway_bump_version.VersionTarget is shared_versioning.VersionTarget
    assert gateway_bump_version.bump_version is shared_versioning.bump_version
    assert gateway_bump_version.canonical_pep440 is shared_versioning.canonical_pep440
    assert gateway_bump_version.check_versions is shared_versioning.check_versions
    assert gateway_bump_version.increment_version is shared_versioning.increment_version
    assert gateway_bump_version.init_version_target is shared_versioning.init_version_target
    assert gateway_bump_version.package_json_target is shared_versioning.package_json_target
    assert gateway_bump_version.pyproject_target is shared_versioning.pyproject_target
    assert gateway_bump_version.read_version is shared_versioning.read_version
    assert gateway_bump_version.resolve_bump_spec is shared_versioning.resolve_bump_spec
    for duplicate in (
        "def atomic_write",
        "def _render_version",
        "def write_version",
        "def increment",
        "VERSION_PATTERNS",
        "import tempfile",
        "import os",
        "from contextlib import suppress",
    ):
        assert duplicate not in source, duplicate


def test_bump_version_keeps_gateway_host_target_map() -> None:
    targets = gateway_bump_version.VERSION_TARGETS
    assert gateway_bump_version.REPO_ROOT == ROOT
    assert gateway_bump_version.CANONICAL_TARGET == "pyproject.toml"
    assert [(target.name, target.path, target.format) for target in targets] == [
        ("pyproject.toml", "pyproject.toml", "pep440"),
        ("__init__.py", "app/__init__.py", "semver"),
        ("package.json", "web/package.json", "semver"),
    ]
    by_name = {target.name: target for target in targets}
    assert by_name["pyproject.toml"].section == "project"
    assert by_name["package.json"].root_json_key == "version"
    assert gateway_bump_version.VERSION_RE.pattern == r"^\d+\.\d+\.\d+$"
    assert gateway_bump_version.check_versions(ROOT, targets, canonical="pyproject.toml") == []


def test_export_openapi_script_delegates_generic_helpers_to_shared_package() -> None:
    source = EXPORT_OPENAPI_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.openapi import" in source
    assert "iter_operations as _shared_iter_operations" in source
    assert gateway_export_openapi.render is shared_openapi.render_json
    assert gateway_export_openapi._shared_iter_operations is shared_openapi.iter_operations
    assert gateway_export_openapi.HTTP_METHODS == (
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
    )
    for duplicate in (
        "def render(",
        "json.dumps(",
    ):
        assert duplicate not in source, duplicate


def test_export_openapi_filters_the_gateway_seven_method_policy_and_order() -> None:
    schema = {
        "paths": {
            "/a": {
                "trace": {"operationId": "traceA", "tags": ["t"]},
                "put": {"operationId": "putA", "tags": ["t"]},
                "post": {"operationId": "postA", "tags": ["t"]},
                "get": {"operationId": "getA", "tags": ["t"]},
            }
        }
    }
    methods = [method for _, method, _ in gateway_export_openapi.iter_operations(schema)]
    assert methods == ["get", "post", "put"]
    descriptor = gateway_export_openapi.build_operations(schema)
    assert [operation["id"] for operation in descriptor["operations"]] == [
        "getA",
        "postA",
        "putA",
    ]


def test_export_openapi_keeps_gateway_bootstrap_security_and_layout() -> None:
    import scripts.export_openapi as exporter

    assert exporter.ROOT == ROOT
    assert exporter.DEFAULT_OUTPUT == ROOT / "web" / "src" / "api" / "openapi.json"
    assert exporter.scope_registry_output() == ROOT / "app" / "auth" / "token_scope_registry.json"
    assert exporter.operation_ids_output(exporter.DEFAULT_OUTPUT) == (
        exporter.DEFAULT_OUTPUT.parent / "operation-ids.json"
    )
    assert exporter.operations_output(exporter.DEFAULT_OUTPUT) == (
        exporter.DEFAULT_OUTPUT.parent / "generated" / "operations.json"
    )
    assert {"build_schema", "apply_security", "snapshot_drift", "main"} <= set(dir(exporter))


def test_export_public_api_script_delegates_generic_helpers_to_shared_package() -> None:
    source = EXPORT_PUBLIC_API_SCRIPT.read_text(encoding="utf-8")
    assert "from quoin_devtools.openapi import" in source
    assert "prune_unreferenced_schemas" in source
    assert "validate_openapi" in source
    assert gateway_export_public_api.render is shared_openapi.render_json
    for duplicate in (
        "def _schema_refs(",
        "def _pruned_schemas(",
        "def render(",
        "json.dumps(",
    ):
        assert duplicate not in source, duplicate


def test_export_public_api_keeps_gateway_allowlist_and_contract_path() -> None:
    assert gateway_export_public_api.ROOT == ROOT
    assert gateway_export_public_api.DEFAULT_OUTPUT == ROOT / "contracts" / "openapi-v1.json"
    assert gateway_export_public_api.ids_output(gateway_export_public_api.DEFAULT_OUTPUT) == (
        ROOT / "contracts" / "operation-ids.json"
    )
