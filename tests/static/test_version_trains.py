"""Version-train drift guards.

CI trains are aligned UP to the Docker images (decision D21 in the
pattern catalog): the backend workflow's setup-uv python must match the
Dockerfile ``python`` major.minor, and the frontend workflow's
setup-node version must match the Dockerfile ``node`` major. Both are
parsed textually (workflow YAML keys and Dockerfile FROM lines) so the
guard does not depend on YAML quirks such as the ``on`` key.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _dockerfile_versions() -> dict[str, tuple[int, ...]]:
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    versions: dict[str, tuple[int, ...]] = {}
    for match in re.finditer(
        r"^FROM\s+(python|node):([0-9]+(?:\.[0-9]+)*)", text, re.MULTILINE
    ):
        versions[match.group(1)] = tuple(int(part) for part in match.group(2).split("."))
    return versions


def _workflow_version(workflow: str, key: str) -> tuple[int, ...]:
    ci_text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    match = re.search(rf"{key}:\s*[\"']?([0-9]+(?:\.[0-9]+)*)[\"']?", ci_text)
    assert match is not None, f"{workflow} has no {key}"
    return tuple(int(part) for part in match.group(1).split("."))


def test_ci_python_matches_dockerfile_python_major_minor() -> None:
    docker_versions = _dockerfile_versions()
    assert "python" in docker_versions, "Dockerfile has no python FROM line"
    ci_python = _workflow_version("backend.yml", "python-version")
    docker_python = docker_versions["python"]
    assert ci_python[:2] == docker_python[:2], (
        f"backend.yml python {ci_python} drifts from Dockerfile python {docker_python}"
    )


def test_ci_node_matches_dockerfile_node_major() -> None:
    docker_versions = _dockerfile_versions()
    assert "node" in docker_versions, "Dockerfile has no node FROM line"
    ci_node = _workflow_version("frontend.yml", "node-version")
    docker_node = docker_versions["node"]
    assert ci_node[0] == docker_node[0], (
        f"frontend.yml node {ci_node} drifts from Dockerfile node {docker_node}"
    )
