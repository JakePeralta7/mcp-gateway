"""Tmp-path tests for bump_version.py: check/increment and write atomicity.

The module-level ``VERSION_PATHS`` are pointed at a throwaway tree so the
real version files are never touched. The atomicity tests simulate a write
failure part-way through a bump and assert the already-written files are
rolled back (no split-brain versions).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "bump_version_under_test", REPO_ROOT / "bump_version.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bump_version = _load_module()


@pytest.fixture
def version_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A minimal three-location version tree at version 1.2.3."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "mcp-gateway"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    (tmp_path / "src" / "mcp_gateway").mkdir(parents=True)
    (tmp_path / "src" / "mcp_gateway" / "__init__.py").write_text(
        '__version__ = "1.2.3"\n', encoding="utf-8"
    )
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        '{\n  "name": "mcp-gateway-web",\n  "version": "1.2.3"\n}\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        bump_version,
        "VERSION_PATHS",
        {
            "pyproject.toml": tmp_path / "pyproject.toml",
            "__init__.py": tmp_path / "src" / "mcp_gateway" / "__init__.py",
            "package.json": tmp_path / "web" / "package.json",
        },
    )
    return tmp_path


def _versions(tree: Path) -> dict[str, str | None]:
    return {name: bump_version.read_current(name) for name in bump_version.VERSION_PATHS}


def test_check_passes_when_all_locations_agree(version_tree: Path) -> None:
    bump_version.check()


def test_check_fails_when_a_location_is_tampered(version_tree: Path) -> None:
    path = bump_version.VERSION_PATHS["package.json"]
    path.write_text(path.read_text(encoding="utf-8").replace("1.2.3", "9.9.9"), encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        bump_version.check()
    assert excinfo.value.code == 1


@pytest.mark.parametrize(
    ("argument", "expected"),
    [("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0"), ("4.5.6", "4.5.6")],
)
def test_bump_updates_every_location(version_tree: Path, argument: str, expected: str) -> None:
    bump_version.bump(argument)

    assert set(_versions(version_tree).values()) == {expected}
    assert bump_version.read_current("pyproject.toml") == expected


def test_bump_to_current_version_is_a_noop(version_tree: Path) -> None:
    bump_version.bump("1.2.3")
    assert set(_versions(version_tree).values()) == {"1.2.3"}


def test_bump_rejects_invalid_version(version_tree: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        bump_version.bump("1.2")
    assert excinfo.value.code == 1
    assert set(_versions(version_tree).values()) == {"1.2.3"}


def test_failed_second_write_rolls_back_the_first(
    version_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Partial-write safety: a failure mid-bump leaves no split versions."""
    real_write = bump_version.atomic_write
    calls = {"count": 0}

    def flaky_write(path: Path, text: str) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("simulated disk failure")
        real_write(path, text)

    monkeypatch.setattr(bump_version, "atomic_write", flaky_write)

    with pytest.raises(OSError, match="simulated disk failure"):
        bump_version.bump("2.0.0")

    assert set(_versions(version_tree).values()) == {"1.2.3"}
    assert bump_version.read_current("pyproject.toml") == "1.2.3"
    assert not list(version_tree.rglob("*.tmp"))


def test_failed_first_write_leaves_everything_untouched(
    version_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def always_fail(path: Path, text: str) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(bump_version, "atomic_write", always_fail)

    with pytest.raises(OSError, match="simulated disk failure"):
        bump_version.bump("2.0.0")

    assert set(_versions(version_tree).values()) == {"1.2.3"}
    assert not list(version_tree.rglob("*.tmp"))
