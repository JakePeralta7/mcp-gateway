"""Check the built wheel's shape before it can be published.

Fails when the wheel is not exactly the ``mcp-gateway-client`` 0.1.0 wheel for
``mcp_gateway_client``, when it carries tests, caches, dotenv files, the
lockfile or the scripts, when ``py.typed`` or the generated models are absent,
or when its metadata does not declare Python >= 3.14 and the two runtime
dependencies.

Usage::

    uv build --no-sources
    uv run python scripts/check_wheel.py
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from collections.abc import Sequence
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DIST = PROJECT_DIR / "dist"

DISTRIBUTION = "mcp-gateway-client"
VERSION = "0.1.0"
PACKAGE = "mcp_gateway_client"

REQUIRED_ENTRIES = (
    f"{PACKAGE}/__init__.py",
    f"{PACKAGE}/py.typed",
    f"{PACKAGE}/client.py",
    f"{PACKAGE}/models/_generated.py",
    f"{PACKAGE}/registry.py",
)

FORBIDDEN_ENTRY = re.compile(
    r"(^|/)(tests?|scripts)/|__pycache__|[.]env|uv[.]lock|pyproject[.]toml$"
)


def check_wheel(wheel: Path) -> list[str]:
    """Every problem with ``wheel``; empty means it is publishable."""
    problems: list[str] = []
    expected_name = f"{PACKAGE.replace('_', '_')}-{VERSION}"
    if wheel.suffix != ".whl":
        problems.append(f"not a wheel: {wheel.name}")
    if not wheel.name.startswith(f"{PACKAGE}-{VERSION}-"):
        problems.append(f"unexpected wheel name {wheel.name!r} (want {expected_name}-*)")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        bad = sorted(name for name in names if FORBIDDEN_ENTRY.search(name))
        if bad:
            problems.append(f"forbidden wheel entries: {bad}")
        missing = [entry for entry in REQUIRED_ENTRIES if entry not in names]
        if missing:
            problems.append(f"missing wheel entries: {missing}")
        metadata_name = next((name for name in names if name.endswith(".dist-info/METADATA")), None)
        if metadata_name is None:
            problems.append("wheel has no .dist-info/METADATA")
            return problems
        metadata = archive.read(metadata_name).decode("utf-8")
    if f"Name: {DISTRIBUTION}" not in metadata:
        problems.append(f"METADATA does not name {DISTRIBUTION}")
    if f"Version: {VERSION}" not in metadata:
        problems.append(f"METADATA does not declare version {VERSION}")
    if "Requires-Python: >=3.14" not in metadata:
        problems.append("METADATA does not declare Requires-Python: >=3.14")
    for dependency in ("httpx", "pydantic"):
        if not re.search(
            rf"^Requires-Dist: {dependency}([^A-Za-z0-9_-]|$)", metadata, re.MULTILINE
        ):
            problems.append(f"METADATA does not require {dependency}")
    return problems


def wheels_in(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.whl"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dist", type=Path, default=DEFAULT_DIST, help="directory holding the wheel"
    )
    args = parser.parse_args(argv)
    wheels = wheels_in(args.dist)
    if len(wheels) != 1:
        print(
            f"expected exactly one wheel in {args.dist}, found {[wheel.name for wheel in wheels]}",
            file=sys.stderr,
        )
        return 1
    problems = check_wheel(wheels[0])
    if problems:
        for problem in problems:
            print(f"failure: {problem}", file=sys.stderr)
        return 1
    print(f"{wheels[0].name} OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
