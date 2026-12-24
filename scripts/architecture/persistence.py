"""Static check for persistence-layer import direction.

``app.db`` is infrastructure: it must not import the MCP domain package
(``app.mcps``) or the YAML catalog it loads at import time.
"""

from __future__ import annotations

import ast
from pathlib import Path

from scripts.architecture.audit import SOURCE_ROOT

FORBIDDEN_PREFIX = "app.mcps"

_PACKAGE = "app.db"


def _resolved_imports(path: Path) -> set[str]:
    """Absolute module names imported by ``path`` (package: app.db)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = _PACKAGE.split(".")
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.level == 0:
                names.add(node.module)
            else:
                base = package[: len(package) - (node.level - 1)]
                names.add(".".join([*base, node.module]))
    return names


def check_persistence(root: Path | None = None) -> list[str]:
    """Return violations for db/*.py importing app.mcps."""
    root = root or SOURCE_ROOT
    db_dir = root / "db"
    if not db_dir.is_dir():
        return [f"db package is missing at {db_dir}"]
    violations: list[str] = []
    for path in sorted(db_dir.glob("*.py"), key=lambda candidate: candidate.name):
        module = f"app.db.{path.stem}"
        for imported in sorted(_resolved_imports(path)):
            if imported == FORBIDDEN_PREFIX or imported.startswith(FORBIDDEN_PREFIX + "."):
                violations.append(f"{module} imports {imported} (db -> mcps is forbidden)")
    return sorted(violations)
