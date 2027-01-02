"""CI integrity guards.

Adapted from Ampy3's ``tests/test_ci_integrity.py``: the gateway splits CI
into ``backend.yml``, ``frontend.yml`` and ``browser-e2e.yml``, so each guard
applies to all three workflows. These tests fail if someone drops the top-level
``permissions`` restriction or a job timeout, or removes the workflow
concurrency group.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ("backend.yml", "frontend.yml", "browser-e2e.yml")
CONCURRENCY_SUFFIXES = {
    "backend.yml": "backend",
    "frontend.yml": "frontend",
    "browser-e2e.yml": "browser",
}

# Visible, independently requireable pull-request e2e checks. Keep these
# module lists in sync with the e2e matrix in backend.yml; removing a suite or
# module from gating must fail this guard.
REQUIRED_E2E_SUITES = ("auth", "security", "rbac", "hitl", "ha")
EXPECTED_SECURITY_MARKED_MODULES = frozenset({"tests/e2e/test_security.py"})
REQUIRED_E2E_GATING_MODULES = frozenset(
    {
        "tests/e2e/test_auth.py",
        "tests/e2e/test_api_tokens.py",
        "tests/e2e/test_mcp_endpoint.py",
        "tests/e2e/test_oauth.py",
        "tests/e2e/test_oidc_groups_gate.py",
        "tests/e2e/test_setup.py",
        "tests/e2e/test_setup_token.py",
        "tests/e2e/test_user_auth_audit.py",
        "tests/e2e/test_security.py",
        "tests/e2e/test_secret_env.py",
        "tests/e2e/test_config_core.py",
        "tests/e2e/test_trusted_cas.py",
        "tests/e2e/test_user_agent_self_service.py",
        "tests/e2e/test_user_resource_access.py",
        "tests/e2e/test_rbac.py",
        "tests/e2e/test_user_group_workspaces.py",
        "tests/e2e/test_policies.py",
        "tests/e2e/test_workspaces.py",
        "tests/e2e/test_hitl_approvals.py",
        "tests/e2e/test_hitl_recheck.py",
        "tests/e2e/test_approval_expiry_cas.py",
        "tests/e2e/test_approval_notifier.py",
        "tests/e2e/test_ha_safety.py",
        "tests/e2e/test_rate_limits.py",
        "tests/e2e/test_audit.py",
        "tests/e2e/test_audit_filters.py",
        "tests/e2e/test_audit_gaps.py",
        "tests/e2e/test_audit_query.py",
        "tests/e2e/test_audit_drift.py",
        "tests/e2e/test_retention.py",
        "tests/e2e/test_catalog_management.py",
        "tests/e2e/test_catalog_revisions.py",
        "tests/e2e/test_skill_catalog.py",
    }
)


def _workflow(name: str) -> dict[str, Any]:
    text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict), f"{name} did not parse to a mapping"
    return loaded


def test_ci_top_level_permissions_are_read_only() -> None:
    for name in WORKFLOWS:
        workflow = _workflow(name)
        assert workflow["permissions"] == {"contents": "read"}, name


def test_ci_every_job_has_a_timeout() -> None:
    for name in WORKFLOWS:
        workflow = _workflow(name)
        for job_name, job in workflow["jobs"].items():
            timeout = job.get("timeout-minutes")
            assert isinstance(timeout, int) and timeout > 0, (
                f"{name}: job {job_name} has no positive timeout-minutes"
            )


def test_workflow_concurrency_groups_cancel_stale_runs() -> None:
    for name in WORKFLOWS:
        workflow = _workflow(name)
        concurrency = workflow["concurrency"]
        suffix = CONCURRENCY_SUFFIXES[name]
        expected = (
            f"${{{{ github.workflow }}}}-{suffix}-"
            "${{ github.event_name }}-${{ github.ref }}"
        )
        assert concurrency["group"] == expected, name
        assert concurrency["cancel-in-progress"] is True, name


def test_schedule_and_manual_runs_do_not_share_push_concurrency_group() -> None:
    group = _workflow("backend.yml")["concurrency"]["group"]
    ref = "refs/heads/main"

    def evaluated(event_name: str) -> str:
        return (
            group.replace("${{ github.workflow }}", "Backend")
            .replace("${{ github.event_name }}", event_name)
            .replace("${{ github.ref }}", ref)
        )

    assert len({evaluated("push"), evaluated("schedule"), evaluated("workflow_dispatch")}) == 3


def test_every_workflow_step_is_a_run_or_a_uses_step() -> None:
    # GitHub only accepts `working-directory` on `run` steps; on a `uses` step
    # it is an unexpected key and the workflow fails validation when triggered.
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(workflow, dict), path.name
        for job_name, job in (workflow.get("jobs") or {}).items():
            for index, step in enumerate(job.get("steps") or []):
                where = (path.name, job_name, index)
                assert ("run" in step) ^ ("uses" in step), where
                if "uses" in step:
                    assert "working-directory" not in step, where


def test_publish_admin_mcp_workflow_is_least_privilege_and_not_cancelling() -> None:
    workflow = _workflow("publish-gateway-admin-mcp.yml")
    assert workflow["permissions"] == {"contents": "read"}
    concurrency = workflow["concurrency"]
    assert concurrency["group"] == "publish-mcp-gateway-admin-mcp-${{ github.ref }}"
    assert concurrency["cancel-in-progress"] is False
    job = workflow["jobs"]["publish"]
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    assert isinstance(job["timeout-minutes"], int) and job["timeout-minutes"] > 0


def test_release_concurrency_groups_cannot_deadlock() -> None:
    # A main push starts standalone backend/frontend CI, the release top
    # level, and release's reusable gate calls into backend.yml/frontend.yml.
    # All five evaluated groups must be pairwise distinct: if a gate shared
    # the release top-level group the release run would deadlock waiting on
    # it; if both gates shared a group they would cancel each other.
    release = _workflow("release.yml")
    release_group = release["concurrency"]["group"]
    assert release_group == "build-and-release-${{ github.ref }}"
    assert release["concurrency"]["cancel-in-progress"] is False

    ref = "refs/heads/main"
    event_name = "push"
    evaluated: set[str] = {release_group.replace("${{ github.ref }}", ref)}
    for name, workflow_name in (("backend.yml", "Backend"), ("frontend.yml", "Frontend")):
        group = _workflow(name)["concurrency"]["group"]
        for caller in (workflow_name, "Build and Release"):
            evaluated.add(
                group.replace("${{ github.workflow }}", caller)
                .replace("${{ github.event_name }}", event_name)
                .replace("${{ github.ref }}", ref)
            )
    assert len(evaluated) == 5


def test_version_check_workflows_install_quoin_devtools_first() -> None:
    # tools/bump_version.py imports quoin_devtools.versioning, so every
    # workflow that runs it must install the exact-pinned helper (or sync the
    # locked uv dev environment) in that job before the check.
    invocations = 0
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(workflow, dict), path.name
        for job_name, job in (workflow.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            steps = job.get("steps") or []
            for index, step in enumerate(steps):
                run = step.get("run", "")
                if not isinstance(run, str) or "python tools/bump_version.py" not in run:
                    continue
                invocations += 1
                earlier = "\n".join(str(previous.get("run", "")) for previous in steps[:index])
                assert "quoin-devtools==0.1.0" in earlier or "uv sync --frozen" in earlier, (
                    f"{path.name}:{job_name} runs bump_version.py before installing quoin-devtools"
                )
    assert invocations, "no workflow runs tools/bump_version.py"


def test_release_installs_exact_quoin_devtools_before_version_check() -> None:
    workflow = _workflow("release.yml")
    steps = workflow["jobs"]["build-and-push"]["steps"]
    setup_python_index = next(
        index
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/setup-python@")
    )
    install_index = next(
        index for index, step in enumerate(steps) if step.get("name") == "Install quoin-devtools"
    )
    check_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Verify version files agree"
    )
    tag_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Verify tag matches project version"
    )
    buildx_index = next(
        index
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("docker/setup-buildx-action@")
    )
    assert setup_python_index < install_index < check_index < tag_index < buildx_index
    setup_python_pin = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
    assert steps[setup_python_index]["uses"] == setup_python_pin
    assert f"{setup_python_pin} # v7" in (
        REPO_ROOT / ".github" / "workflows" / "release.yml"
    ).read_text(encoding="utf-8")
    install = steps[install_index]
    assert set(install) == {"name", "run"}
    assert install["run"] == (
        'python -m pip install --disable-pip-version-check "quoin-devtools==0.1.0"'
    )
    assert steps[check_index]["run"] == "python tools/bump_version.py check"


def _e2e_matrix_paths(workflow: dict[str, Any]) -> list[str]:
    includes = workflow["jobs"]["e2e"]["strategy"]["matrix"]["include"]
    paths: list[str] = []
    for entry in includes:
        paths.extend(str(entry["paths"]).split())
    return paths


def _security_marked_modules() -> set[str]:
    """Modules that carry pytest's ``security`` marker, via AST resolution.

    Detects ``pytest.mark.security``/``mark.security`` (including ``mark``
    import aliases) and ``from pytest.mark import security [as alias]`` so a
    renamed or aliased marker cannot silently bypass the gating guard.
    """
    marked: set[str] = set()
    for path in (REPO_ROOT / "tests" / "e2e").glob("test_*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mark_aliases: set[str] = {"mark"}
        security_aliases: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                if node.module == "pytest" and alias.name == "mark":
                    mark_aliases.add(alias.asname or alias.name)
                if node.module == "pytest.mark" and alias.name == "security":
                    security_aliases.add(alias.asname or alias.name)
        uses_marker = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "security":
                value = node.value
                if isinstance(value, ast.Attribute) and value.attr in mark_aliases:
                    uses_marker = True
                elif isinstance(value, ast.Name) and value.id in mark_aliases:
                    uses_marker = True
            elif isinstance(node, ast.Name) and node.id in security_aliases:
                uses_marker = True
        if uses_marker:
            marked.add(f"tests/e2e/{path.name}")
    return marked


def test_backend_e2e_gating_and_nightly_triggers_are_present() -> None:
    workflow = _workflow("backend.yml")
    trigger = workflow.get("on", workflow.get(True))
    assert isinstance(trigger, dict)
    assert trigger["schedule"], "backend.yml has no scheduled full e2e trigger"
    assert trigger["schedule"][0]["cron"]
    assert "workflow_dispatch" in trigger

    jobs = workflow["jobs"]
    assert jobs["e2e"]["if"] == (
        "github.event_name != 'schedule' && github.event_name != 'workflow_dispatch'"
    )
    assert jobs["e2e-full"]["if"] == (
        "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    )


def test_e2e_jobs_provision_real_services_and_docker_runtime() -> None:
    workflow = _workflow("backend.yml")
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    assert isinstance(compose, dict)
    compose_services = compose["services"]
    for job_name in ("e2e", "e2e-full"):
        job = workflow["jobs"][job_name]
        services = job["services"]
        assert services["postgres"]["image"] == compose_services["db"]["image"]
        assert services["clickhouse"]["image"] == compose_services["clickhouse"]["image"]
        assert "@sha256:" in services["postgres"]["image"]
        assert "@sha256:" in services["clickhouse"]["image"]
        # The ClickHouse image disables network login for the default user
        # unless access management is enabled; conftest connects over HTTP.
        assert services["clickhouse"]["env"]["CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT"] == "1"
        assert job["env"]["GATEWAY_TEST_DATABASE_URL"].endswith("/gateway_test")
        assert job["env"]["GATEWAY_TEST_CLICKHOUSE_URL"] == "http://127.0.0.1:8123"
        names = [step.get("name") for step in job["steps"]]
        assert "Pre-pull e2e catalog images" in names
        assert "Run e2e tests (CI services)" in names
        assert any(step["run"] == "uv sync --frozen" for step in job["steps"] if "run" in step)
        # The runner's real Docker daemon is the container runtime for e2e.
        assert job["runs-on"] == "ubuntu-latest"


def test_e2e_gating_matrix_covers_required_suites_and_modules() -> None:
    workflow = _workflow("backend.yml")
    includes = workflow["jobs"]["e2e"]["strategy"]["matrix"]["include"]
    assert set(REQUIRED_E2E_SUITES) <= {entry["suite"] for entry in includes}
    paths = _e2e_matrix_paths(workflow)
    assert len(paths) == len(set(paths)), "a module is duplicated across e2e suites"
    assert REQUIRED_E2E_GATING_MODULES <= set(paths)
    for path in paths:
        assert (REPO_ROOT / path).is_file(), path
        assert path.startswith("tests/e2e/test_")
    # Every module carrying the security marker must be in the gating matrix,
    # not only the nightly full run; the pin makes a new marked module explicit.
    security_marked = _security_marked_modules()
    assert security_marked == EXPECTED_SECURITY_MARKED_MODULES
    assert security_marked <= set(paths)


def test_backup_restore_job_runs_real_pg_round_trip_fail_closed() -> None:
    workflow = _workflow("backend.yml")
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    assert isinstance(compose, dict)
    job = workflow["jobs"]["backup-restore"]
    assert job["runs-on"] == "ubuntu-latest"
    # Dedicated visible gating lane: runs on every event, no schedule-only gate.
    assert "if" not in job
    services = job["services"]
    assert services["postgres"]["image"] == compose["services"]["db"]["image"]
    assert "@sha256:" in services["postgres"]["image"]
    assert job["env"]["GATEWAY_TEST_DATABASE_URL"] == (
        "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway_test"
    )
    steps = job["steps"]
    install = next(
        step for step in steps if step.get("name") == "Install PostgreSQL 19 client tools"
    )
    assert "postgresql-client-19" in install["run"]
    assert "/usr/lib/postgresql/19/bin/pg_dump --version" in install["run"]
    assert "/usr/lib/postgresql/19/bin/pg_restore --version" in install["run"]
    assert 'echo "/usr/lib/postgresql/19/bin" >> "$GITHUB_PATH"' in install["run"]
    run_step = next(
        step for step in steps if step.get("name") == "Run real-PG backup/restore round-trip"
    )
    assert run_step["run"] == "uv run pytest tests/e2e/test_backup.py -q"
    assert any(step.get("run") == "uv sync --frozen" for step in steps)


def test_real_pg_backup_restore_test_is_out_of_static_and_never_skips() -> None:
    static_source = (REPO_ROOT / "tests" / "static" / "test_backup.py").read_text(encoding="utf-8")
    e2e_source = (REPO_ROOT / "tests" / "e2e" / "test_backup.py").read_text(encoding="utf-8")
    assert "test_real_postgres_dump_restore_round_trip" not in static_source
    assert "test_real_postgres_dump_restore_round_trip" in e2e_source
    assert "pytest.mark.skipif" not in e2e_source
    assert "pytest.skip(" not in e2e_source
    assert "pytest.fail(" in e2e_source
    assert "pg_dump" in e2e_source and "pg_restore" in e2e_source


def test_scheduled_e2e_full_job_runs_whole_e2e_tree() -> None:
    workflow = _workflow("backend.yml")
    steps = workflow["jobs"]["e2e-full"]["steps"]
    run = next(step["run"] for step in steps if step.get("name") == "Run e2e tests (CI services)")
    # The dedicated backup-restore job owns the pg_dump/pg_restore round-trip
    # (the e2e job deliberately does not install those client tools).
    assert run == "uv run pytest tests/e2e -q --ignore=tests/e2e/test_backup.py"
    matrix_run = next(
        step["run"]
        for step in workflow["jobs"]["e2e"]["steps"]
        if step.get("name") == "Run e2e tests (CI services)"
    )
    assert "${{ matrix.paths }}" in matrix_run
