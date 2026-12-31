"""Tmp-path tests for tools/bump_version.py: check/increment and write atomicity.

The module-level ``REPO_ROOT`` is pointed at a throwaway tree so the real
version files are never touched. The generic target-map, parity, rendering,
atomic/rollback guarantees come from the exact-pinned ``quoin-devtools`` shared
versioning helper; these tests verify the gateway's target map, CLI/output/exit
codes, dry-run and the integration still rolls back on a write failure.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from quoin_devtools import versioning as shared_versioning

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "bump_version_under_test", REPO_ROOT / "tools" / "bump_version.py"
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
    (tmp_path / "app").mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text('__version__ = "1.2.3"\n', encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        '{\n  "name": "mcp-gateway-web",\n  "version": "1.2.3"\n}\n', encoding="utf-8"
    )
    monkeypatch.setattr(bump_version, "REPO_ROOT", tmp_path)
    return tmp_path


def _versions(tree: Path) -> dict[str, str | None]:
    return {
        target.name: bump_version.read_current(target.name)
        for target in bump_version.VERSION_TARGETS
    }


def _path_for(target_name: str) -> str:
    return next(
        target.path for target in bump_version.VERSION_TARGETS if target.name == target_name
    )


def test_target_map_preserves_gateway_sources() -> None:
    targets = {target.name: target for target in bump_version.VERSION_TARGETS}
    assert list(targets) == ["pyproject.toml", "__init__.py", "package.json"]
    assert targets["pyproject.toml"].path == "pyproject.toml"
    assert targets["pyproject.toml"].format == "pep440"
    assert targets["pyproject.toml"].section == "project"
    assert targets["__init__.py"].path == "app/__init__.py"
    assert targets["__init__.py"].format == "semver"
    assert targets["package.json"].path == "web/package.json"
    assert targets["package.json"].format == "semver"
    assert targets["package.json"].root_json_key == "version"
    assert bump_version.REPO_ROOT == REPO_ROOT
    assert bump_version.CANONICAL_TARGET == "pyproject.toml"
    assert (
        bump_version.check_versions(
            REPO_ROOT, bump_version.VERSION_TARGETS, canonical="pyproject.toml"
        )
        == []
    )


def test_check_passes_when_all_locations_agree(
    version_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bump_version.check()
    out = capsys.readouterr().out
    assert "Canonical version: 1.2.3" in out
    assert out.count(" OK") == 3
    assert set(_versions(version_tree).values()) == {"1.2.3"}


@pytest.mark.parametrize("target", ["pyproject.toml", "__init__.py", "package.json"])
def test_check_fails_when_a_location_is_tampered(version_tree: Path, target: str) -> None:
    path = version_tree / _path_for(target)
    path.write_text(path.read_text(encoding="utf-8").replace("1.2.3", "9.9.9"), encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        bump_version.check()
    assert excinfo.value.code == 1


def test_check_rejects_invalid_version_even_when_sources_agree(
    version_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for relative in ("pyproject.toml", "app/__init__.py", "web/package.json"):
        path = version_tree / relative
        path.write_text(
            path.read_text(encoding="utf-8").replace("1.2.3", "not-a-version"), encoding="utf-8"
        )

    with pytest.raises(SystemExit) as excinfo:
        bump_version.check()
    assert excinfo.value.code == 1
    out = capsys.readouterr().out
    assert "pyproject.toml: 'not-a-version' is not a supported PEP 440 version" in out


def test_check_passes_on_the_real_repository(capsys: pytest.CaptureFixture[str]) -> None:
    bump_version.check()
    out = capsys.readouterr().out
    assert "Canonical version: " in out
    assert out.count(" OK") == 3
    assert "MISMATCH" not in out


@pytest.mark.parametrize(
    ("argument", "expected"),
    [("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0"), ("4.5.6", "4.5.6")],
)
def test_bump_updates_every_location(
    version_tree: Path,
    argument: str,
    expected: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bump_version.bump(argument)

    assert set(_versions(version_tree).values()) == {expected}
    assert bump_version.read_current("pyproject.toml") == expected
    out = capsys.readouterr().out
    assert f"Bumping version 1.2.3 -> {expected}" in out
    assert "Verifying..." in out
    assert "Done." in out


def test_bump_to_current_version_is_a_noop(
    version_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bump_version.bump("1.2.3")
    assert set(_versions(version_tree).values()) == {"1.2.3"}
    assert "Version is already 1.2.3; nothing to change." in capsys.readouterr().out


@pytest.mark.parametrize("raw", ["1.2", "0.2.0-alpha.1", "v1.2.3", "nope", "1.2.3.4"])
def test_bump_rejects_invalid_version(
    version_tree: Path, raw: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        bump_version.bump(raw)
    assert excinfo.value.code == 1
    assert f"Invalid version {raw!r}" in capsys.readouterr().out
    assert set(_versions(version_tree).values()) == {"1.2.3"}


def test_bump_canonicalizes_leading_zero_explicit_version(
    version_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bump_version.bump("01.02.03")
    assert "Version is already 1.2.3; nothing to change." in capsys.readouterr().out
    assert set(_versions(version_tree).values()) == {"1.2.3"}

    assert bump_version.main(["01.02.04"]) == 0
    out = capsys.readouterr().out
    assert "Bumping version 1.2.3 -> 1.2.4" in out
    assert "01.02.04" not in out
    assert "Done." in out
    assert set(_versions(version_tree).values()) == {"1.2.4"}


def test_bump_prints_shared_problems_before_generic_error(
    version_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(bump_version, "verify", lambda version: True)
    monkeypatch.setattr(
        bump_version,
        "check_versions",
        lambda *args, **kwargs: ["package.json: stale post-bump version"],
    )

    with pytest.raises(SystemExit) as excinfo:
        bump_version.bump("2.0.0")
    assert excinfo.value.code == 1
    out = capsys.readouterr().out
    problem_index = out.index("package.json: stale post-bump version")
    error_index = out.index("ERROR: not all locations were updated to 2.0.0")
    assert problem_index < error_index


def test_bump_dry_run_reports_changes_and_writes_nothing(
    version_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bump_version.bump("2.0.0", dry_run=True)
    out = capsys.readouterr().out
    assert "Bumping version 1.2.3 -> 2.0.0" in out
    for name in ("pyproject.toml", "__init__.py", "package.json"):
        assert f"{name:<18} 1.2.3 -> 2.0.0" in out
    assert "(dry run: nothing written)" in out
    assert "Verifying..." not in out
    assert set(_versions(version_tree).values()) == {"1.2.3"}


@pytest.mark.parametrize("arguments", [["--dry-run", "2.0.0"], ["2.0.0", "--dry-run"]])
def test_cli_dry_run_reports_changes_and_writes_nothing(
    version_tree: Path, arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert bump_version.main(arguments) == 0
    out = capsys.readouterr().out
    assert "Bumping version 1.2.3 -> 2.0.0" in out
    assert "(dry run: nothing written)" in out
    assert set(_versions(version_tree).values()) == {"1.2.3"}


def test_bump_only_updates_root_package_json_version(version_tree: Path) -> None:
    package = version_tree / "web" / "package.json"
    package.write_text(
        '{\n  "name": "mcp-gateway-web",\n  "version": "1.2.3",\n'
        '  "dependencies": {"nested": {"version": "9.9.9"}}\n}\n',
        encoding="utf-8",
    )

    bump_version.bump("2.0.0")

    text = package.read_text(encoding="utf-8")
    assert '  "version": "2.0.0"' in text
    assert '"nested": {"version": "9.9.9"}' in text


def test_writes_three_unique_files_atomically(
    version_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = shared_versioning._write_text_atomic
    written: list[Path] = []

    def spy_write(path: Path, text: str) -> None:
        written.append(Path(path))
        real_write(path, text)

    monkeypatch.setattr(shared_versioning, "_write_text_atomic", spy_write)
    bump_version.bump("2.0.0")

    assert len(written) == 3
    assert len(set(written)) == 3
    assert set(written) == {
        version_tree / "pyproject.toml",
        version_tree / "app" / "__init__.py",
        version_tree / "web" / "package.json",
    }


def test_main_preserves_cli_output_and_exit_codes(
    version_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bump_version.main(["check"]) == 0
    assert "Canonical version: 1.2.3" in capsys.readouterr().out

    assert bump_version.main([]) == 1
    assert capsys.readouterr().out.startswith("Usage: python tools/bump_version.py")

    assert bump_version.main(["not-a-version"]) == 1
    assert "Invalid version 'not-a-version'" in capsys.readouterr().out

    assert bump_version.main(["patch"]) == 0
    captured = capsys.readouterr()
    assert "Bumping version 1.2.3 -> 1.2.4" in captured.out
    assert "Done." in captured.out

    (version_tree / "web" / "package.json").write_text(
        '{"name": "mcp-gateway-web", "version": "9.9.9"}\n', encoding="utf-8"
    )
    assert bump_version.main(["check"]) == 1
    assert "9.9.9" in capsys.readouterr().out


def test_failed_write_rolls_back_everything(
    version_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Partial-write safety: a failure at any write leaves no split versions."""
    real_write = shared_versioning._write_text_atomic

    def flaky_writer(fail_at: int) -> Any:
        calls = {"count": 0}

        def flaky_write(path: Path, text: str) -> None:
            calls["count"] += 1
            if calls["count"] == fail_at:
                raise OSError("simulated disk failure")
            real_write(path, text)

        return flaky_write

    # Three unique files are written; fail at each write position.
    for fail_at in range(1, 4):
        monkeypatch.setattr(shared_versioning, "_write_text_atomic", flaky_writer(fail_at))

        with pytest.raises(OSError, match="simulated disk failure"):
            bump_version.bump("2.0.0")

        assert set(_versions(version_tree).values()) == {"1.2.3"}, fail_at
        assert bump_version.read_current("pyproject.toml") == "1.2.3"
        assert not list(version_tree.rglob("*.tmp"))
