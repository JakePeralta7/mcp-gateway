"""CI integrity guards.

Adapted from Ampy3's ``tests/test_ci_integrity.py``: the gateway splits CI
into ``backend.yml`` and ``frontend.yml``, so each guard applies to both
workflows. These tests fail if someone drops the top-level
``permissions`` restriction or a job timeout, or removes the workflow
concurrency group.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ("backend.yml", "frontend.yml")
CONCURRENCY_SUFFIXES = {
    "backend.yml": "backend",
    "frontend.yml": "frontend",
}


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
        assert (
            concurrency["group"] == f"${{{{ github.workflow }}}}-{suffix}-${{{{ github.ref }}}}"
        ), name
        assert concurrency["cancel-in-progress"] is True, name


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
    evaluated: set[str] = {release_group.replace("${{ github.ref }}", ref)}
    for name, workflow_name in (("backend.yml", "Backend"), ("frontend.yml", "Frontend")):
        group = _workflow(name)["concurrency"]["group"]
        evaluated.add(
            group.replace("${{ github.workflow }}", workflow_name).replace("${{ github.ref }}", ref)
        )
        evaluated.add(
            group.replace("${{ github.workflow }}", "Build and Release").replace(
                "${{ github.ref }}", ref
            )
        )
    assert len(evaluated) == 5
