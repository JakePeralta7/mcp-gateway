#!/usr/bin/env python
"""Bump the app version in every location where it is defined.

The ``version`` under ``[project]`` in pyproject.toml is the source of truth;
a bump rewrites every location to match it:

    pyproject.toml                  [project] version
    app/__init__.py                 __version__
    web/package.json                version

Usage:
    python tools/bump_version.py 0.2.0     # Set an explicit version (X.Y.Z)
    python tools/bump_version.py minor     # Increment major | minor | patch
    python tools/bump_version.py check     # Verify all locations agree; edit nothing

No git commit or tag is created.
"""

import os
import re
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

VERSION_PATHS = {
    "pyproject.toml": REPO_ROOT / "pyproject.toml",
    "__init__.py": REPO_ROOT / "app" / "__init__.py",
    "package.json": REPO_ROOT / "web" / "package.json",
}

VERSION_PATTERNS = {
    "pyproject.toml": r'^version\s*=\s*"(?P<version>[^"]+)"',
    "__init__.py": r'^__version__\s*=\s*"(?P<version>[^"]+)"',
    "package.json": r'^\s*"version"\s*:\s*"(?P<version>[^"]+)"',
}

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

USAGE = "Usage: python tools/bump_version.py 0.2.0 | major | minor | patch | check"


def read_current(name: str) -> str | None:
    path = VERSION_PATHS[name]
    text = path.read_text(encoding="utf-8")
    match = re.search(VERSION_PATTERNS[name], text, re.MULTILINE)
    return match.group("version") if match else None


def atomic_write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically (temp file in the same directory +
    ``os.replace``), preserving the file's previous permission bits.

    A crash or I/O error mid-write can then never leave a truncated version
    file behind: readers see either the complete old contents or the
    complete new contents.
    """
    try:
        mode = path.stat().st_mode
    except OSError:
        mode = None
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _render_version(name: str, version: str) -> tuple[str, str]:
    """Return ``(current_text, new_text)`` for *name* with *version* applied."""
    path = VERSION_PATHS[name]
    text = path.read_text(encoding="utf-8")
    match = re.search(VERSION_PATTERNS[name], text, re.MULTILINE)
    if match is None:
        raise RuntimeError(f"Could not locate the version field in {path}")
    start, end = match.span("version")
    return text, f"{text[:start]}{version}{text[end:]}"


def write_version(name: str, version: str) -> None:
    _, rendered = _render_version(name, version)
    atomic_write(VERSION_PATHS[name], rendered)


def increment(current: str, part: str) -> str:
    major, minor, patch = (int(piece) for piece in current.split("."))
    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    elif part == "patch":
        patch += 1
    return f"{major}.{minor}.{patch}"


def verify(version: str) -> bool:
    ok = True
    for name in VERSION_PATHS:
        value = read_current(name)
        matches = value == version
        ok = ok and matches
        marker = "OK" if matches else "MISMATCH"
        print(f"  {name:<18} {value or 'MISSING':<12} {marker}")
    return ok


def check() -> None:
    current = read_current("pyproject.toml")
    if current is None:
        print("Could not determine the current version from pyproject.toml.")
        sys.exit(1)
    print(f"Canonical version: {current}")
    if not verify(current):
        sys.exit(1)


def bump(raw: str) -> None:
    current = read_current("pyproject.toml")
    if current is None:
        print("Could not determine the current version from pyproject.toml.")
        sys.exit(1)

    if raw in ("major", "minor", "patch"):
        new = increment(current, raw)
    elif VERSION_RE.match(raw):
        new = raw
    else:
        print(f"Invalid version {raw!r}: expected X.Y.Z or major|minor|patch.")
        sys.exit(1)

    if new == current:
        print(f"Version is already {current}; nothing to change.")
        return

    print(f"Bumping version {current} -> {new}")
    # Render every file first, then write each atomically. If a write fails
    # part-way, roll the already-written files back to their previous
    # contents so a crashed bump never leaves the three locations split
    # between the old and new versions.
    rendered = {name: _render_version(name, new) for name in VERSION_PATHS}
    previous_by_name = {name: read_current(name) for name in VERSION_PATHS}
    written: list[str] = []
    try:
        for name in VERSION_PATHS:
            atomic_write(VERSION_PATHS[name], rendered[name][1])
            written.append(name)
            print(f"  {name:<18} {previous_by_name[name]} -> {new}")
    except BaseException:
        for name in written:
            with suppress(OSError):
                atomic_write(VERSION_PATHS[name], rendered[name][0])
        raise

    print("Verifying...")
    if not verify(new):
        print(f"ERROR: not all locations were updated to {new}")
        sys.exit(1)
    print("Done.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(USAGE)
        sys.exit(1)
    try:
        check() if sys.argv[1] == "check" else bump(sys.argv[1])
    except Exception as e:  # noqa: BLE001 - CLI top-level error report
        print(f"Error: {e}")
        sys.exit(1)
