#!/usr/bin/env python
"""Bump the app version in every location where it is defined.

The ``version`` under ``[project]`` in pyproject.toml is the source of truth;
a bump rewrites every location to match it:

    pyproject.toml                  [project] version
    app/__init__.py                 __version__
    web/package.json                version

Generic target-map parsing, parity checks, bump resolution, atomic
all-or-nothing writes and rollback-on-failure come from the exact-pinned
``quoin-devtools`` package (``quoin_devtools.versioning``); the gateway keeps
its host target map, strict X.Y.Z explicit-version rule and CLI output/exit
codes.

Usage:
    python tools/bump_version.py 0.2.0     # Set an explicit version (X.Y.Z)
    python tools/bump_version.py minor     # Increment major | minor | patch
    python tools/bump_version.py check     # Verify all locations agree; edit nothing

Optional ``--dry-run`` (with a bump target) reports the changes without
writing any file. No git commit or tag is created.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path

from quoin_devtools.versioning import (
    VersionChange,
    VersionTarget,
    bump_version,
    canonical_pep440,
    check_versions,
    increment_version,
    init_version_target,
    package_json_target,
    pyproject_target,
    read_version,
    resolve_bump_spec,
)

__all__ = [
    "CANONICAL_TARGET",
    "REPO_ROOT",
    "USAGE",
    "VERSION_RE",
    "VERSION_TARGETS",
    "VersionChange",
    "VersionTarget",
    "bump",
    "bump_version",
    "canonical_pep440",
    "check",
    "check_versions",
    "increment_version",
    "init_version_target",
    "main",
    "package_json_target",
    "pyproject_target",
    "read_current",
    "read_version",
    "resolve_bump_spec",
    "verify",
]

REPO_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_TARGET = "pyproject.toml"

# The host target map: canonical root pyproject version plus the app and web
# mirrors. Paths are relative to REPO_ROOT so the root is configurable in
# tests without editing the map.
VERSION_TARGETS: tuple[VersionTarget, ...] = (
    pyproject_target("pyproject.toml", name="pyproject.toml"),
    init_version_target("app/__init__.py", name="__init__.py"),
    package_json_target("web/package.json", name="package.json"),
)

# The gateway release is plain X.Y.Z (PEP 440 and SemVer agree); major, minor
# and patch increment or the explicit strict X.Y.Z spelling are accepted.
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

USAGE = "Usage: python tools/bump_version.py 0.2.0 | major | minor | patch | check"

_NAME_WIDTH = 18


def _target(name: str) -> VersionTarget:
    for target in VERSION_TARGETS:
        if target.name == name:
            return target
    raise KeyError(name)


def read_current(name: str) -> str | None:
    try:
        return read_version(REPO_ROOT, _target(name))
    except OSError, ValueError:
        return None


def verify(version: str) -> bool:
    ok = True
    for target in VERSION_TARGETS:
        value = read_current(target.name)
        matches = value == version
        ok = ok and matches
        marker = "OK" if matches else "MISMATCH"
        print(f"  {target.name:<{_NAME_WIDTH}} {value or 'MISSING':<12} {marker}")
    return ok


def check() -> None:
    current = read_current(CANONICAL_TARGET)
    if current is None:
        print("Could not determine the current version from pyproject.toml.")
        sys.exit(1)
    print(f"Canonical version: {current}")
    rows_ok = verify(current)
    problems = check_versions(REPO_ROOT, VERSION_TARGETS, canonical=CANONICAL_TARGET)
    for problem in problems:
        print(problem)
    if not rows_ok or problems:
        sys.exit(1)


def bump(raw: str, *, dry_run: bool = False) -> None:
    current = read_current(CANONICAL_TARGET)
    if current is None:
        print("Could not determine the current version from pyproject.toml.")
        sys.exit(1)

    if raw not in ("major", "minor", "patch") and not VERSION_RE.match(raw):
        print(f"Invalid version {raw!r}: expected X.Y.Z or major|minor|patch.")
        sys.exit(1)
    # Shared PEP 440 canonicalization keeps comparison, display output, writes
    # and verified targets aligned for explicit inputs such as 01.02.03.
    new = canonical_pep440(resolve_bump_spec(current, raw))

    if new == current:
        print(f"Version is already {current}; nothing to change.")
        return

    print(f"Bumping version {current} -> {new}")
    # The shared helper renders/validates every target before writing each
    # file atomically and rolls already-written files back on a partial write
    # failure.
    changes: list[VersionChange] = bump_version(
        REPO_ROOT,
        VERSION_TARGETS,
        new,
        canonical=CANONICAL_TARGET,
        dry_run=dry_run,
    )
    for change in changes:
        print(f"  {change.target:<{_NAME_WIDTH}} {change.old} -> {change.new}")

    if dry_run:
        print("(dry run: nothing written)")
        return

    print("Verifying...")
    rows_ok = verify(new)
    problems = check_versions(REPO_ROOT, VERSION_TARGETS, canonical=CANONICAL_TARGET)
    for problem in problems:
        print(problem)
    if not rows_ok or problems:
        print(f"ERROR: not all locations were updated to {new}")
        sys.exit(1)
    print("Done.")


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    dry_run = "--dry-run" in arguments
    positional = [argument for argument in arguments if argument != "--dry-run"]
    if not positional:
        print(USAGE)
        return 1
    try:
        if positional[0] == "check":
            check()
        else:
            bump(positional[0], dry_run=dry_run)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:  # noqa: BLE001 - CLI top-level error report
        print(f"Error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
