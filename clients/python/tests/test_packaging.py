"""Packaging metadata and the wheel-shape gate."""

from __future__ import annotations

import tomllib
from pathlib import Path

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
