"""Static checks for cross-package import direction.

Final acceptance for the import-boundary wave: the audit kernel is owned by
:mod:`mcp_gateway.audit.record` (the `proxy.audit` module is a one-release
shim for proxy-internal callers only), and gateway OIDC trust is owned by
:mod:`mcp_gateway.security.tls` instead of the MCP domain package.
"""

from __future__ import annotations

import ast
from pathlib import Path

from scripts.architecture.audit import SOURCE_ROOT

AUDIT_SHIM = "mcp_gateway.proxy.audit"
MCP_TRUST = "mcp_gateway.mcps.ca_bundle"


def _module_name(root: Path, path: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(("mcp_gateway", *parts))


def _resolved_imports(path: Path, module: str) -> set[str]:
    """Fully-qualified names imported by ``path`` (absolute and relative)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = module.rpartition(".")[0]
    resolved: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                target = node.module or ""
            else:
                parts = package.split(".")
                target = ".".join(parts[: len(parts) - (node.level - 1)])
                if node.module:
                    target = f"{target}.{node.module}" if target else node.module
            resolved.add(target)
            resolved.update(f"{target}.{alias.name}" for alias in node.names if alias.name != "*")
    return resolved


def _imports(resolved: set[str], target: str) -> bool:
    return any(module == target or module.startswith(f"{target}.") for module in resolved)


def _in_package(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def check_boundaries(root: Path | None = None) -> list[str]:
    """Return violations of the audit and auth import direction."""
    root = root or SOURCE_ROOT
    if not root.is_dir():
        return [f"source package is missing at {root}"]
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        module = _module_name(root, path)
        resolved = _resolved_imports(path, module)
        if not _in_package(module, "mcp_gateway.proxy") and _imports(resolved, AUDIT_SHIM):
            violations.append(
                f"{module} imports {AUDIT_SHIM} "
                "(import the audit kernel from mcp_gateway.audit.record)"
            )
        if _in_package(module, "mcp_gateway.auth") and _imports(resolved, MCP_TRUST):
            violations.append(
                f"{module} imports {MCP_TRUST} "
                "(auth -> mcps trust is forbidden; use mcp_gateway.security.tls)"
            )
    return sorted(violations)
