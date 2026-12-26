"""Audit package boundary: audit.record owns the kernel and proxy.audit is gone."""

from __future__ import annotations

import ast
from pathlib import Path

from app.audit import record as audit_record

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "app"
PROXY_AUDIT = SOURCE_ROOT / "proxy" / "audit.py"

# The request-scoped context and audit API owned by app.audit.record.
PUBLIC_KERNEL = (
    "AuditContext",
    "audit_request_context",
    "bind_audit_identity",
    "current_audit_context",
    "details",
    "hash_args",
    "record_audit",
)

SHIM = "app.proxy.audit"


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(SOURCE_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(("app", *parts))


def _containing_package(path: Path) -> str:
    module = _module_name(path)
    if path.name == "__init__.py":
        return module
    return module.rpartition(".")[0]


def _resolved_imports(path: Path) -> set[str]:
    """Fully-qualified names imported by ``path`` (absolute and relative)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    resolved: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                target = node.module or ""
            else:
                package = _containing_package(path)
                for _ in range(node.level - 1):
                    package = package.rpartition(".")[0]
                target = f"{package}.{node.module}" if node.module else package
            resolved.add(target)
            resolved.update(f"{target}.{alias.name}" for alias in node.names if alias.name != "*")
    return resolved


def _imports_shim(path: Path) -> bool:
    return any(name == SHIM or name.startswith(f"{SHIM}.") for name in _resolved_imports(path))


def test_audit_record_owns_the_public_kernel() -> None:
    for name in PUBLIC_KERNEL:
        assert hasattr(audit_record, name), name


def test_proxy_audit_compatibility_shim_is_removed() -> None:
    assert not PROXY_AUDIT.exists()


def test_audit_package_does_not_import_proxy() -> None:
    offenders = {
        _module_name(path): sorted(
            name
            for name in _resolved_imports(path)
            if name == "app.proxy" or name.startswith("app.proxy.")
        )
        for path in (SOURCE_ROOT / "audit").rglob("*.py")
        if any(
            name == "app.proxy" or name.startswith("app.proxy.") for name in _resolved_imports(path)
        )
    }
    assert not offenders, offenders


def test_no_module_imports_the_removed_audit_shim() -> None:
    violators = {_module_name(path) for path in SOURCE_ROOT.rglob("*.py") if _imports_shim(path)}
    assert not violators, (
        f"import the audit kernel from app.audit.record instead of {SHIM}: {sorted(violators)}"
    )
