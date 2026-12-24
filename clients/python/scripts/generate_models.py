"""Generate the mcp-gateway wire models from the committed public contract.

Reads ``contracts/openapi-v1.json`` (the versioned public contract exported by
``scripts/export_public_api.py` in the mcp-gateway repo) and writes
``src/mcp_gateway_client/models/_generated.py`` with the pinned
``datamodel-code-generator``. The output is deterministic (no timestamp
header, explicit isolated ruff formatting), so regenerating and diffing is a
meaningful check.

Usage::

    uv run python scripts/generate_models.py
    uv run python scripts/generate_models.py --check
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OPENAPI_PATH = ROOT / "contracts" / "openapi-v1.json"
PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_DIR / "src" / "mcp_gateway_client" / "models" / "_generated.py"

GENERATOR_OPTIONS = (
    "--input-file-type",
    "openapi",
    "--output-model-type",
    "pydantic_v2.BaseModel",
    "--target-python-version",
    "3.14",
    "--use-standard-collections",
    "--use-union-operator",
    "--use-annotated",
    "--field-constraints",
    "--use-default",
    "--deserialize-default-values",
    "enum",
    "--disable-timestamp",
    "--no-formatters",
    "--openapi-scopes",
    "schemas",
    "paths",
    "--use-operation-id-as-name",
)

RUFF_LINE_LENGTH = "100"
RUFF_SELECT = "E,W,F,I,UP,B,C4"


def build_command(output: Path) -> list[str]:
    """The exact generator command, independent of where it is run from."""
    return [
        sys.executable,
        "-m",
        "datamodel_code_generator",
        "--input",
        OPENAPI_PATH.relative_to(ROOT).as_posix(),
        *GENERATOR_OPTIONS,
        "--output",
        str(output),
    ]


def render(output: Path) -> None:
    """Regenerate ``output`` from the public contract.

    Formatting and lint fixes run with an explicit, isolated ruff
    configuration so the result does not depend on where ``output`` lives.
    """
    if not OPENAPI_PATH.is_file():
        raise FileNotFoundError(f"public OpenAPI contract not found: {OPENAPI_PATH}")
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(build_command(output), cwd=ROOT, check=True)
    _ruff("format", "--isolated", "--line-length", RUFF_LINE_LENGTH, str(output))
    _ruff(
        "check",
        "--isolated",
        "--fix",
        "--line-length",
        RUFF_LINE_LENGTH,
        "--select",
        RUFF_SELECT,
        "--ignore",
        "E501",
        str(output),
    )
    _ruff("format", "--isolated", "--line-length", RUFF_LINE_LENGTH, str(output))


def is_current(output: Path = DEFAULT_OUTPUT) -> bool:
    """Whether the committed models equal a fresh generation, byte for byte.

    The fresh generation is rendered into a throwaway directory: a check must
    never write inside the shipped package (an interrupted run would leave a
    file that could be packaged).
    """
    if not output.is_file():
        return False
    with tempfile.TemporaryDirectory() as directory:
        fresh = Path(directory) / output.name
        render(fresh)
        return fresh.read_text(encoding="utf-8") == output.read_text(encoding="utf-8")


def _ruff(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "ruff", *args], cwd=ROOT, check=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="destination file (default: src/mcp_gateway_client/models/_generated.py)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed file is current instead of rewriting it",
    )
    args = parser.parse_args(argv)
    if args.check:
        if not is_current(args.output):
            print(
                f"{args.output} is stale"
                " (regenerate with uv run python scripts/generate_models.py)",
                file=sys.stderr,
            )
            return 1
        print(f"{args.output} is current.")
        return 0
    render(args.output)
    print(f"generated {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
