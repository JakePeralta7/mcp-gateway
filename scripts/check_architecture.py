"""Run service-free architecture checks.

Usage::

    uv run python scripts/check_architecture.py --all
    uv run python scripts/check_architecture.py --api
    uv run python scripts/check_architecture.py --audit
    uv run python scripts/check_architecture.py --auth
    uv run python scripts/check_architecture.py --catalogs
    uv run python scripts/check_architecture.py --composition
    uv run python scripts/check_architecture.py --config
    uv run python scripts/check_architecture.py --middleware
    uv run python scripts/check_architecture.py --resources

Every check must be able to fail. Checks are added here as their architecture
slice lands; no check is registered until it has a real completeness rule.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "src"))

# The architecture modules import mcp_gateway.config, which loads
# bootstrap.toml at import time. In a clean checkout (CI) that git-ignored
# file does not exist, so point the config loader at a throwaway bootstrap
# with a dummy master key -- the same pattern as
# scripts/export_openapi.py. These checks never connect to the database the
# DSN names, and a real bootstrap (env var or ./bootstrap.toml) is left
# untouched; production entrypoints still require the real file.
_BOOTSTRAP_DIR: tempfile.TemporaryDirectory[str] | None = None


def _ensure_bootstrap() -> None:
    global _BOOTSTRAP_DIR
    current = os.environ.get("MCP_GATEWAY_BOOTSTRAP")
    if current and Path(current).exists():
        return
    if Path("bootstrap.toml").exists():
        return
    _BOOTSTRAP_DIR = tempfile.TemporaryDirectory(prefix="mcp-gateway-arch-")
    path = Path(_BOOTSTRAP_DIR.name) / "bootstrap.toml"
    master_key = base64.b64encode(b"0" * 32).decode("ascii")
    path.write_text(
        "[bootstrap]\n"
        'database_url = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"\n'
        f'master_key = "{master_key}"\n',
        encoding="utf-8",
    )
    os.environ["MCP_GATEWAY_BOOTSTRAP"] = str(path)


_ensure_bootstrap()

from scripts.architecture.api import check_api  # noqa: E402
from scripts.architecture.audit import check_audit  # noqa: E402
from scripts.architecture.auth import check_auth  # noqa: E402
from scripts.architecture.catalogs import check_catalogs  # noqa: E402
from scripts.architecture.composition import check_composition  # noqa: E402
from scripts.architecture.config import check_config  # noqa: E402
from scripts.architecture.middleware import check_middleware  # noqa: E402
from scripts.architecture.resources import check_resources  # noqa: E402

Check = Callable[[], list[str]]

CHECKS: dict[str, Check] = {
    "api": check_api,
    "audit": check_audit,
    "auth": check_auth,
    "catalogs": check_catalogs,
    "composition": check_composition,
    "config": check_config,
    "middleware": check_middleware,
    "resources": check_resources,
}


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="run every check (default)")
    for name in CHECKS:
        parser.add_argument(f"--{name}", action="store_true", help=f"run the {name} check")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    selected = [name for name in CHECKS if getattr(args, name)]
    names = list(CHECKS) if args.all or not selected else selected
    violations: list[str] = []
    for name in names:
        violations.extend(f"[{name}] {message}" for message in CHECKS[name]())
    if violations:
        print("architecture checks failed:", file=sys.stderr)
        for message in violations:
            print(f"  - {message}", file=sys.stderr)
        return 1
    print(f"architecture checks passed: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
