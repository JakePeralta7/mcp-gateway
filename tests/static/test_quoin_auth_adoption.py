"""EAB-1 ratchet: auth primitives come from the exact-pinned quoin-auth.

The package is the reviewed shared implementation; the host keeps only its
policy (cookie names/flags/TTLs, secrets, session and setup-token persistence,
framework glue). This test fails if a duplicated primitive grows back or the
pin moves without a deliberate update here.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import quoin_auth

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "src" / "mcp_gateway"
PYPROJECT = ROOT / "pyproject.toml"
LOCKFILE = ROOT / "uv.lock"

PIN = "quoin-auth==0.1.0"
PINNED_VERSION = "0.1.0"

MIGRATED_MODULES = {
    "auth/csrf.py": {"CsrfCodec", "session_binding", "cookie_args"},
    "auth/keys.py": {"hash_session_token"},
    "auth/sessions.py": {"hash_session_token", "new_session_token"},
    "auth/bootstrap.py": {"SetupTokenPolicy", "SetupTokenState", "MAX_SETUP_ATTEMPTS"},
}

# The primitives each module used to own locally; the shared package now does.
FORBIDDEN_LOCAL_IMPORTS = {
    "auth/csrf.py": {"hashlib", "hmac", "secrets"},
    "auth/keys.py": {"hashlib"},
    "auth/sessions.py": {"secrets"},
    "auth/bootstrap.py": {"hmac", "secrets"},
}

FORBIDDEN_LOCAL_DEFINITIONS = {
    "auth/csrf.py": {
        "_signing_key",
        "_constant_time_equals",
        "_expected_mac",
        "session_binding",
    },
}


def _source(relative_path: str) -> str:
    return (SOURCE_ROOT / relative_path).read_text(encoding="utf-8")


def _tree(relative_path: str) -> ast.Module:
    return ast.parse(_source(relative_path), filename=relative_path)


def _imported_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def _imported_quoin_symbols(tree: ast.Module) -> set[str]:
    symbols: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("quoin_auth")
        ):
            symbols.update(alias.name for alias in node.names)
    return symbols


def _defined_names(tree: ast.Module) -> set[str]:
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _assigned_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_dependency_is_the_exact_reviewed_pin() -> None:
    assert PIN in PYPROJECT.read_text(encoding="utf-8")
    lock = LOCKFILE.read_text(encoding="utf-8")
    assert re.search(r'name = "quoin-auth"\r?\nversion = "0\.1\.0"', lock), (
        "uv.lock does not resolve quoin-auth 0.1.0"
    )
    assert 'specifier = "==0.1.0"' in lock


def test_installed_package_is_the_pinned_version() -> None:
    assert quoin_auth.__version__ == PINNED_VERSION


@pytest.mark.parametrize(("relative_path", "symbols"), MIGRATED_MODULES.items())
def test_module_uses_the_shared_symbols(relative_path: str, symbols: set[str]) -> None:
    imported = _imported_quoin_symbols(_tree(relative_path))
    assert symbols <= imported, f"{relative_path} is missing quoin_auth symbols"


@pytest.mark.parametrize(("relative_path", "modules"), FORBIDDEN_LOCAL_IMPORTS.items())
def test_module_does_not_reimplement_shared_primitives(
    relative_path: str, modules: set[str]
) -> None:
    assert not (_imported_modules(_tree(relative_path)) & modules), relative_path


@pytest.mark.parametrize(("relative_path", "names"), FORBIDDEN_LOCAL_DEFINITIONS.items())
def test_module_does_not_redefine_shared_helpers(relative_path: str, names: set[str]) -> None:
    tree = _tree(relative_path)
    assert not (_defined_names(tree) & names), relative_path


def test_csrf_module_has_no_local_token_format_constants() -> None:
    assigned = _assigned_names(_tree("auth/csrf.py"))
    assert "_TOKEN_VERSION" not in assigned
    assert "_MAX_TOKEN_LEN" not in assigned
