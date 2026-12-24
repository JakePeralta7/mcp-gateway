"""Version-train drift guards.

CI trains are aligned UP to the Docker images (decision D21 in the
pattern catalog): the backend workflow's setup-uv python must match the
Dockerfile ``python`` major.minor, and the frontend workflow's
setup-node version must match the Dockerfile ``node`` major. Both are
parsed textually (workflow YAML keys and Dockerfile FROM lines) so the
guard does not depend on YAML quirks such as the ``on`` key.

``docs/toolchain.md`` is the documented baseline for every other pin
(pnpm, PostgreSQL image, GitHub actions, the uv image, the ruff target):
its ``Baseline`` and ``Exceptions`` tables are parsed here and checked
against the real workflow, Dockerfile, compose, package and pyproject
values, so a pin bump must update the document in the same commit.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC = REPO_ROOT / "docs" / "toolchain.md"


def _dockerfile_versions() -> dict[str, tuple[int, ...]]:
    text = (REPO_ROOT / "docker" / "app.Dockerfile").read_text(encoding="utf-8")
    versions: dict[str, tuple[int, ...]] = {}
    for match in re.finditer(r"^FROM\s+(python|node):([0-9]+(?:\.[0-9]+)*)", text, re.MULTILINE):
        versions[match.group(1)] = tuple(int(part) for part in match.group(2).split("."))
    return versions


def _workflow_version(workflow: str, key: str) -> tuple[int, ...]:
    ci_text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    match = re.search(rf"{key}:\s*[\"']?([0-9]+(?:\.[0-9]+)*)[\"']?", ci_text)
    assert match is not None, f"{workflow} has no {key}"
    return tuple(int(part) for part in match.group(1).split("."))


def _table_rows(section: str) -> list[dict[str, str]]:
    text = DOC.read_text(encoding="utf-8")
    assert f"## {section}" in text, f"docs/toolchain.md has no ## {section} table"
    block = text.split(f"## {section}", 1)[1].split("\n## ", 1)[0]
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        if all(set(cell) <= {"-"} for cell in cells):
            continue
        if header is None:
            header = cells
            continue
        rows.append(dict(zip(header, cells, strict=True)))
    assert header is not None, f"docs/toolchain.md ## {section} has no table header"
    return rows


def _baseline() -> dict[str, str]:
    return {row["Tool"]: row["Baseline"] for row in _table_rows("Baseline")}


def _exceptions(tool: str) -> set[str]:
    return {row["Pin"] for row in _table_rows("Exceptions") if row["Tool"] == tool}


def _action_pins(workflow: str, action: str) -> set[tuple[str, str]]:
    text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    return {
        (match.group(2), match.group(1))
        for match in re.finditer(
            rf"uses:\s*{re.escape(action)}@([0-9a-f]{{40}})\s*#\s*(v[0-9.]+)", text
        )
    }


def _assert_action_pin(tool: str, workflow: str, action: str) -> None:
    baseline = _baseline()[tool]
    exceptions = _exceptions(tool)
    pins = {f"{version}@{sha}" for version, sha in _action_pins(workflow, action)}
    assert pins, f"{workflow} does not use {action}"
    assert pins <= {baseline, *exceptions}, (
        f"{tool}: {sorted(pins)} is neither the documented baseline {baseline!r} "
        f"nor an exception {sorted(exceptions)}"
    )
    assert exceptions <= pins, (
        f"{tool}: stale exception rows {sorted(exceptions - pins)} are not pinned anywhere"
    )


def test_ci_python_matches_dockerfile_python_major_minor() -> None:
    docker_versions = _dockerfile_versions()
    assert "python" in docker_versions, "docker/app.Dockerfile has no python FROM line"
    ci_python = _workflow_version("backend.yml", "python-version")
    docker_python = docker_versions["python"]
    assert ci_python[:2] == docker_python[:2], (
        f"backend.yml python {ci_python} drifts from docker/app.Dockerfile python {docker_python}"
    )


def test_ci_node_matches_dockerfile_node_major() -> None:
    docker_versions = _dockerfile_versions()
    assert "node" in docker_versions, "docker/app.Dockerfile has no node FROM line"
    ci_node = _workflow_version("frontend.yml", "node-version")
    docker_node = docker_versions["node"]
    assert ci_node[0] == docker_node[0], (
        f"frontend.yml node {ci_node} drifts from docker/app.Dockerfile node {docker_node}"
    )


def test_documented_python_runtime_matches_ci_and_dockerfile() -> None:
    documented = tuple(int(part) for part in _baseline()["Python runtime"].split("."))
    assert documented[:2] == _workflow_version("backend.yml", "python-version")[:2]
    assert documented[:2] == _dockerfile_versions()["python"][:2]


def test_documented_python_floor_matches_pyproject() -> None:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^requires-python\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match is not None
    assert _baseline()["Python floor"] == match.group(1)


def test_documented_node_runtime_matches_ci_and_dockerfile() -> None:
    documented = int(_baseline()["Node runtime"].split(".")[0])
    assert documented == _workflow_version("frontend.yml", "node-version")[0]
    assert documented == _dockerfile_versions()["node"][0]


def test_documented_pnpm_matches_ci_package_json_and_dockerfile() -> None:
    documented = _baseline()["pnpm"]
    workflow = (REPO_ROOT / ".github" / "workflows" / "frontend.yml").read_text(encoding="utf-8")
    assert re.search(rf"version:\s*{re.escape(documented)}\b", workflow)
    package = (REPO_ROOT / "web" / "package.json").read_text(encoding="utf-8")
    assert f'"packageManager": "pnpm@{documented}"' in package
    dockerfile = (REPO_ROOT / "docker" / "app.Dockerfile").read_text(encoding="utf-8")
    assert f"pnpm@{documented}" in dockerfile


def test_documented_postgres_image_matches_ci_service_and_compose() -> None:
    documented = _baseline()["PostgreSQL image"]
    backend = (REPO_ROOT / ".github" / "workflows" / "backend.yml").read_text(encoding="utf-8")
    assert f"image: {documented}" in backend
    compose = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert f"image: {documented}" in compose


def test_postgres_image_is_pg19_digest_pinned_with_versioned_pgdata_mount() -> None:
    image = _baseline()["PostgreSQL image"]
    assert re.fullmatch(r"postgres:19-alpine@sha256:[0-9a-f]{64}", image), image
    compose = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "- pgdata:/var/lib/postgresql" in compose
    assert "/var/lib/postgresql/data" not in compose


def test_documented_setup_uv_pin_matches_ci_or_is_an_exception() -> None:
    _assert_action_pin("setup-uv action", "backend.yml", "astral-sh/setup-uv")


def test_documented_setup_node_pin_matches_ci() -> None:
    _assert_action_pin("setup-node action", "frontend.yml", "actions/setup-node")


def test_documented_uv_image_matches_dockerfile() -> None:
    dockerfile = (REPO_ROOT / "docker" / "app.Dockerfile").read_text(encoding="utf-8")
    assert f"uv:{_baseline()['uv image (Dockerfile)']}@" in dockerfile


def test_documented_ruff_target_matches_pyproject() -> None:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'target-version = "{_baseline()["ruff target"]}"' in text
