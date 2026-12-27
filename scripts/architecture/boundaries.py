"""Static checks for cross-package import direction.

The audit kernel is owned by :mod:`app.audit.record`, gateway OIDC trust is
owned by :mod:`app.security.tls`, auth must not import the API package, and the
API and proxy must not import each other. Shared seams live in neutral
top-level modules (``request_providers``, ``grants``, ``approval_notifier``).
"""

from __future__ import annotations

from pathlib import Path

from scripts.architecture._ast import (
    SOURCE_ROOT,
    imports_package,
    in_package,
    module_name,
    parse_file,
    resolved_imports,
)

MCP_TRUST = "app.mcps.ca_bundle"
_FORBIDDEN_EDGES: tuple[tuple[str, str, str], ...] = (
    ("app.auth", MCP_TRUST, "auth -> mcps trust is forbidden; use app.security.tls"),
    ("app.auth", "app.api", "auth -> api is forbidden; use a neutral provider module"),
    ("app.api", "app.proxy", "api -> proxy is forbidden; use a neutral shared module"),
    ("app.proxy", "app.api", "proxy -> api is forbidden; use a neutral shared module"),
)


def check_boundaries(root: Path | None = None) -> list[str]:
    """Return violations of the package import-direction rules."""
    root = root or SOURCE_ROOT
    if not root.is_dir():
        return [f"source package is missing at {root}"]
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        module = module_name(root, path)
        resolved = resolved_imports(
            parse_file(path),
            module=module,
            is_package=path.name == "__init__.py",
        )
        for importer, target, message in _FORBIDDEN_EDGES:
            if in_package(module, importer) and imports_package(resolved, target):
                violations.append(f"{module} imports {target} ({message})")
    return sorted(violations)
