"""Exact-pin ratchet shared by every quoin package.

Each package's adoption test keeps its migration/behaviour contract
(shared symbols, forbidden local re-implementations, parity oracles); this
module owns the one pin contract they all repeated: the dependency is
exactly pinned in pyproject, the lock resolves that version with PyPI
provenance and hashed wheels, and the installed distribution is that version.

For quoin-metrics the installed distribution metadata is authoritative:
``quoin_metrics.__version__`` is a stale module constant in 0.1.1.
"""

from __future__ import annotations

import re
import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "pyproject.toml"
LOCKFILE = ROOT / "uv.lock"

QUOIN_PINS = {
    "quoin-auth": "0.1.0",
    "quoin-backup": "0.1.0",
    "quoin-devtools": "0.1.0",
    "quoin-metrics": "0.1.1",
    "quoin-net": "0.1.0",
    "quoin-web": "0.1.0",
}


@pytest.mark.parametrize(("package", "pinned"), QUOIN_PINS.items())
def test_quoin_pin_is_exact_everywhere(package: str, pinned: str) -> None:
    """Exact pins, lock provenance/hashes and installed versions agree; fails on drift."""
    # Optional extras are allowed in the pin (for example quoin-web[fastapi]).
    assert re.search(
        rf'"{re.escape(package)}(?:\[[^\]]+\])?=={re.escape(pinned)}"',
        PYPROJECT.read_text(encoding="utf-8"),
    )
    lock = LOCKFILE.read_text(encoding="utf-8")
    assert re.search(rf'name = "{re.escape(package)}"\r?\nversion = "{re.escape(pinned)}"', lock), (
        f"uv.lock does not resolve {package} {pinned}"
    )
    assert f'specifier = "=={pinned}"' in lock
    lock_packages = tomllib.loads(lock)["package"]
    resolved = [entry for entry in lock_packages if entry["name"] == package]
    assert len(resolved) == 1, f"uv.lock has {len(resolved)} entries for {package}"
    assert resolved[0]["source"] == {"registry": "https://pypi.org/simple"}
    assert resolved[0]["wheels"], f"uv.lock carries no hashed wheel for {package}"
    assert version(package) == pinned
