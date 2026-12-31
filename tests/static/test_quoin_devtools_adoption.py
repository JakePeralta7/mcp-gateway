"""Adoption contract for shared ``quoin-devtools`` dev/CI tooling.

The gateway keeps host-owned configuration (repo-root-anchored migration-lint
paths, exemption discovery, its COMMANDS table and CI job/required-gate/
mutation checks, service-free router composition, public allowlist/path map
and client generator/contract policies); the generic AST rules,
waivers/exemptions, CLI, workflow parsing, parity comparison, argv step
runner, digest-pinned PostgreSQL container context, OpenAPI
rendering/iteration/freshness/pruning/validation and client
codegen/contract/distribution helpers come from the exact-pinned package.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest
from quoin_devtools import migration_lint as shared_migration_lint
from quoin_devtools import openapi as shared_openapi
from quoin_devtools import verify as shared_verify

import scripts.export_openapi as gateway_export_openapi
import scripts.export_public_api as gateway_export_public_api
import scripts.migration_lint as gateway_migration_lint

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_LINT_SCRIPT = ROOT / "scripts" / "migration_lint.py"
EXPORT_OPENAPI_SCRIPT = ROOT / "scripts" / "export_openapi.py"
EXPORT_PUBLIC_API_SCRIPT = ROOT / "scripts" / "export_public_api.py"
CI_PARITY_TEST = ROOT / "tests" / "static" / "test_ci_parity.py"
VERIFY_SCRIPT = ROOT / "tools" / "verify.py"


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
