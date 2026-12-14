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
        assert concurrency["group"] == "${{ github.workflow }}-${{ github.ref }}", name
        assert concurrency["cancel-in-progress"] is True, name
