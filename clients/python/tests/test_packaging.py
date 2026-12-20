"""Packaging metadata and the wheel-shape gate."""

from __future__ import annotations

import io
import tarfile
import tomllib
from pathlib import Path

from scripts import check_wheel

PROJECT = Path(__file__).resolve().parents[1]


def _pyproject() -> dict:
    return tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))


def test_distribution_identity() -> None:
    project = _pyproject()["project"]
    assert project["name"] == "mcp-gateway-client"
    assert project["version"] == "0.1.0"
    assert project["requires-python"] == ">=3.14"


def test_only_httpx_and_pydantic_are_runtime_dependencies() -> None:
    dependencies = _pyproject()["project"]["dependencies"]
    assert [dependency.split(">=")[0].split("=")[0] for dependency in dependencies] == [
        "httpx",
        "pydantic",
    ]


def test_the_package_ships_py_typed_and_no_tests() -> None:
    package = PROJECT / "src" / "mcp_gateway_client"
    assert (package / "py.typed").is_file()
    assert not list(package.rglob("test_*.py"))


def test_the_wheel_check_script_exists() -> None:
    assert (PROJECT / "scripts" / "check_wheel.py").is_file()


def test_the_lockfile_is_committed_independently() -> None:
    assert (PROJECT / "uv.lock").is_file()
    assert not (PROJECT / ".." / ".." / "pyproject.toml").samefile(PROJECT / "pyproject.toml")


def _sdist(tmp_path: Path, relative_names: list[str]) -> Path:
    archive = tmp_path / "mcp_gateway_client-0.1.0.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name in relative_names:
            payload = b"x"
            info = tarfile.TarInfo(f"mcp_gateway_client-0.1.0/{name}")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return archive


_REQUIRED_SDIST = [
    "PKG-INFO",
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "src/mcp_gateway_client/py.typed",
    "src/mcp_gateway_client/models/_generated.py",
]


def test_a_clean_sdist_passes(tmp_path: Path) -> None:
    archive = _sdist(
        tmp_path,
        [*_REQUIRED_SDIST, "tests/test_client.py", "scripts/check_wheel.py", "uv.lock"],
    )
    assert check_wheel.check_sdist(archive) == []


def test_the_sdist_check_rejects_caches_and_dotenv(tmp_path: Path) -> None:
    archive = _sdist(
        tmp_path,
        [
            *_REQUIRED_SDIST,
            ".import_linter_cache/meta.json",
            ".env",
            "src/mcp_gateway_client/__pycache__/client.cpython-314.pyc",
        ],
    )
    problems = check_wheel.check_sdist(archive)
    assert any("forbidden sdist entries" in problem for problem in problems)
    rendered = "\n".join(problems)
    assert ".import_linter_cache" in rendered
    assert ".env" in rendered
    assert "__pycache__" in rendered
