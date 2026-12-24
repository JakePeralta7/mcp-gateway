"""The client is layered and never imports server code."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "mcp_gateway_client"


def _modules() -> dict[str, ast.Module]:
    return {
        path.relative_to(PACKAGE).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in PACKAGE.rglob("*.py")
    }


def _imports(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_no_module_imports_the_gateway_server_or_the_dispatch_client() -> None:
    for name, tree in _modules().items():
        imported = _imports(tree)
        assert not any(
            module in {"app", "mcp_gateway"} or module.startswith(("app.", "mcp_gateway."))
            for module in imported
        ), name
        assert not any(module.startswith("dispatch_client") for module in imported), name


def test_generated_models_import_nothing_from_the_package() -> None:
    tree = _modules()["models/_generated.py"]
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "generated models must not import package modules"
            assert not (node.module or "").startswith("mcp_gateway_client")


def test_models_do_not_import_higher_layers() -> None:
    for path in (PACKAGE / "models").glob("*.py"):
        name = path.relative_to(PACKAGE).as_posix()
        for module in _imports(_modules()[name]):
            assert not module.startswith(
                (
                    "mcp_gateway_client.executor",
                    "mcp_gateway_client.client",
                    "mcp_gateway_client.plugins",
                )
            ), f"{name} imports {module}"
