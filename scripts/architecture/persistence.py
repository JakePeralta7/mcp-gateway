"""Static check for persistence-layer import direction.

``app.db`` is infrastructure: it must not import the MCP domain package
(``app.mcps``) or the YAML catalog it loads at import time.
"""

from __future__ import annotations

from pathlib import Path

from scripts.architecture._ast import (
    SOURCE_ROOT,
    module_name,
    parse_file,
    resolved_imports,
)

FORBIDDEN_PREFIX = "app.mcps"


def check_persistence(root: Path | None = None) -> list[str]:
    """Return violations for db/*.py importing app.mcps."""
    root = root or SOURCE_ROOT
    db_dir = root / "db"
    if not db_dir.is_dir():
        return [f"db package is missing at {db_dir}"]
    violations: list[str] = []
    for path in sorted(db_dir.glob("*.py"), key=lambda candidate: candidate.name):
        module = module_name(root, path)
        imported_names = resolved_imports(
            parse_file(path),
            module=module,
            is_package=path.name == "__init__.py",
            include_symbols=False,
        )
        for imported in sorted(imported_names):
            if imported == FORBIDDEN_PREFIX or imported.startswith(FORBIDDEN_PREFIX + "."):
                violations.append(f"{module} imports {imported} (db -> mcps is forbidden)")
    return sorted(violations)
