"""Generate the mcp-gateway wire models from the committed public contract.

Reads ``contracts/openapi-v1.json`` (the versioned public contract exported by
``scripts/export_public_api.py` in the mcp-gateway repo) and writes
``src/mcp_gateway_client/models/_generated.py`` with the pinned
``datamodel-code-generator``. Generic codegen invocation, isolated ruff
formatting, deterministic freshness checking and the ``--output``/``--check``
CLI come from the exact-pinned ``quoin_devtools.client`` package; this script
keeps the gateway contract path, generator options and model policy.

Usage::

    uv run python scripts/generate_models.py
    uv run python scripts/generate_models.py --check
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from quoin_devtools.client import (
    DEFAULT_GENERATOR_OPTIONS,
    CodegenConfig,
    build_generator_command,
    codegen_main,
    is_generated_current,
    render_generated,
)

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"
PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_DIR / "src" / "mcp_gateway_client" / "models" / "_generated.py"

GENERATOR_OPTIONS = (
    *DEFAULT_GENERATOR_OPTIONS,
    "--openapi-scopes",
    "schemas",
    "paths",
    "--use-operation-id-as-name",
)

RUFF_LINE_LENGTH = "100"
RUFF_SELECT = "E,W,F,I,UP,B,C4"

CODEGEN_CONFIG = CodegenConfig(
    root=ROOT,
    input_path=OPENAPI_PATH,
    output_path=DEFAULT_OUTPUT,
    generator_options=GENERATOR_OPTIONS,
    ruff_line_length=int(RUFF_LINE_LENGTH),
    ruff_select=RUFF_SELECT,
    ruff_ignore=("E501",),
)


def build_command(output: Path) -> list[str]:
    """The exact generator command, independent of where it is run from."""
    return build_generator_command(CODEGEN_CONFIG, output)


def render(output: Path) -> None:
    """Regenerate ``output`` from the public contract."""
    render_generated(CODEGEN_CONFIG, output)


def is_current(output: Path = DEFAULT_OUTPUT) -> bool:
    """Whether the committed models equal a fresh generation, byte for byte."""
    return is_generated_current(CODEGEN_CONFIG, output)


def main(argv: Sequence[str] | None = None) -> int:
    return codegen_main(CODEGEN_CONFIG, argv)


if __name__ == "__main__":
    raise SystemExit(main())
