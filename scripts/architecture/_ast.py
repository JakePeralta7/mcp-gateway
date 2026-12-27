"""Shared AST plumbing for the service-free architecture checks.

Parsing is cached by (path, mtime_ns, size) so checks that scan the same tree
do not re-parse unchanged files. The remaining helpers centralise the module
name/path mapping, relative-import resolution, and the small declaration probes
each check used to duplicate.
"""

from __future__ import annotations

import ast
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "app"
_PARSE_CACHE: dict[tuple[str, int, int], ast.Module] = {}


def repo_root(root: Path) -> Path:
    """Return the repository root for either a repo root or a source-root argument."""
    if root.name == "app":
        return root.parent
    return root


def main_py_path(root: Path) -> Path:
    """Return ``main.py`` for a checker root argument.

    Checkers receive the flat source root (``app``), so ``main.py`` sits
    directly under ``root``. A repository-root argument also resolves to
    ``app/main.py``.
    """
    nested = root / "app" / "main.py"
    if nested.parent.is_dir():
        return nested
    return root / "main.py"


def parse_file(path: Path) -> ast.Module:
    """Parse ``path`` from the cache when its stat identity is unchanged."""
    stat = path.stat()
    key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    cached = _PARSE_CACHE.get(key)
    if cached is None:
        cached = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _PARSE_CACHE[key] = cached
    return cached


def module_name(root: Path, path: Path) -> str:
    """Dotted ``app.*`` module name for ``path`` under the flat source root."""
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(("app", *parts))


def module_path(root: Path, module: str) -> Path:
    """Source path for an ``app.*`` module name under ``root``."""
    relative = module.removeprefix("app.").split(".")
    return root / Path(*relative).with_suffix(".py")


def class_module_path(root: Path, class_path: str) -> tuple[Path, str]:
    """Split an ``app.pkg.Class`` path into its source file and class name."""
    module, _, class_name = class_path.rpartition(".")
    return module_path(root, module), class_name


def resolved_imports(
    tree: ast.Module,
    *,
    module: str,
    is_package: bool = False,
    include_symbols: bool = True,
) -> set[str]:
    """Fully-qualified names imported by ``tree`` (absolute and relative).

    ``module`` anchors relative imports; ``is_package`` marks ``__init__``
    modules whose containing package is their own name. ``include_symbols``
    adds the imported member names (``pkg.mod.symbol``) alongside module
    targets so ``from pkg import submodule`` is visible to prefix checks.
    """
    package = module if is_package else module.rpartition(".")[0]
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
            if include_symbols:
                resolved.update(
                    f"{target}.{alias.name}" for alias in node.names if alias.name != "*"
                )
    return resolved


def in_package(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def imports_package(resolved: set[str], target: str) -> bool:
    return any(module == target or module.startswith(f"{target}.") for module in resolved)


def call_names(tree: ast.Module) -> set[str]:
    return {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}


def class_def(tree: ast.Module, name: str) -> ast.ClassDef | None:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    return None


def defines_class(tree: ast.Module, name: str) -> bool:
    return class_def(tree, name) is not None


def declares_class(path: Path, name: str) -> bool:
    if not path.exists():
        return False
    return defines_class(parse_file(path), name)


def declares_attr(path: Path, attr: str) -> bool:
    if not path.exists():
        return False
    tree = parse_file(path)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == attr for target in node.targets
        ):
            return True
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == attr:
                return True
    return False


def declares_function(path: Path, name: str) -> bool:
    if not path.exists():
        return False
    tree = parse_file(path)
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        for node in tree.body
    )


def declares_router(path: Path) -> bool:
    try:
        tree = parse_file(path)
    except OSError, SyntaxError:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        is_router = any(
            isinstance(target, ast.Name) and target.id == "router" for target in node.targets
        )
        if not is_router:
            continue
        if isinstance(node.value, ast.Call) and ast.unparse(node.value.func).endswith("APIRouter"):
            return True
    return False
