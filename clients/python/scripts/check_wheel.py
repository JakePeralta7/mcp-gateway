"""Check the built distributions' shape before they can be published.

Fails when the wheel is not exactly the ``mcp-gateway-client`` 0.1.0 wheel for
``mcp_gateway_client``, when it carries tests, caches, dotenv files, the
lockfile or the scripts, when ``py.typed`` or the generated models are absent,
or when its metadata does not declare Python >= 3.14 and the runtime
dependencies (httpx, pydantic, quoin-client). The sdist is gated too (the
publish workflow uploads the whole ``dist/``): it must be the matching 0.1.0
archive, carry the package sources and metadata, and contain no caches,
virtualenvs or dotenv files.

Wheel/sdist inspection comes from the exact-pinned ``quoin_devtools.client``
package; this script keeps the client's distribution/package identity, required
entries, metadata dependencies, the stricter sdist exclusion of the transient
``_generated.check.py`` file and the repository-anchored ``dist`` default.

Usage::

    uv build --no-sources
    uv run python scripts/check_wheel.py
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from quoin_devtools.client import (
    DEFAULT_FORBIDDEN_SDIST,
    spec_from_pyproject,
)
from quoin_devtools.client import check_sdist as shared_check_sdist
from quoin_devtools.client import check_wheel as shared_check_wheel

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DIST = PROJECT_DIR / "dist"

PACKAGE = "mcp_gateway_client"

REQUIRED_ENTRIES = (
    f"{PACKAGE}/client.py",
    f"{PACKAGE}/models/_generated.py",
    f"{PACKAGE}/registry.py",
)

#: The shared sdist policy plus the client's transient check file, which must
#: never enter a source archive.
FORBIDDEN_SDIST_ENTRY = re.compile(
    rf"{DEFAULT_FORBIDDEN_SDIST.pattern}|(^|/)_generated[.]check[.]py$"
)

REQUIRED_SDIST_ENTRIES = (
    "PKG-INFO",
    "pyproject.toml",
    "README.md",
    "LICENSE",
    f"src/{PACKAGE}/py.typed",
    f"src/{PACKAGE}/models/_generated.py",
)

DIST_SPEC = replace(
    spec_from_pyproject(
        PROJECT_DIR,
        package=PACKAGE,
        required_wheel_entries=REQUIRED_ENTRIES,
        required_sdist_entries=REQUIRED_SDIST_ENTRIES,
        required_dependencies=("httpx", "pydantic", "quoin-client"),
    ),
    forbidden_sdist=FORBIDDEN_SDIST_ENTRY,
)

DISTRIBUTION = DIST_SPEC.distribution
VERSION = DIST_SPEC.version


def check_wheel(wheel: Path) -> list[str]:
    """Every problem with ``wheel``; empty means it is publishable."""
    return shared_check_wheel(wheel, DIST_SPEC)


def check_sdist(sdist: Path) -> list[str]:
    """Every problem with ``sdist``; empty means it is publishable."""
    return shared_check_sdist(sdist, DIST_SPEC)


def wheels_in(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.whl"))


def sdists_in(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.tar.gz"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dist", type=Path, default=DEFAULT_DIST, help="directory holding the wheel"
    )
    args = parser.parse_args(argv)
    wheels = wheels_in(args.dist)
    sdists = sdists_in(args.dist)
    if len(wheels) != 1 or len(sdists) != 1:
        print(
            f"expected exactly one wheel and one sdist in {args.dist}, found"
            f" {[wheel.name for wheel in wheels]} and {[sdist.name for sdist in sdists]}",
            file=sys.stderr,
        )
        return 1
    problems = [*check_wheel(wheels[0]), *check_sdist(sdists[0])]
    if problems:
        for problem in problems:
            print(f"failure: {problem}", file=sys.stderr)
        return 1
    print(f"{wheels[0].name} and {sdists[0].name} OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
