"""The model generator is anchored, relative and reproducible."""

from __future__ import annotations

from pathlib import Path

from scripts import generate_models

ROOT = Path(__file__).resolve().parents[3]


def test_paths_are_anchored_to_the_repo_root() -> None:
    assert generate_models.ROOT == ROOT
    assert generate_models.OPENAPI_PATH == ROOT / "api" / "openapi-v1.json"
    assert generate_models.DEFAULT_OUTPUT == (
        ROOT / "clients" / "python" / "src" / "mcp_gateway_client" / "models" / "_generated.py"
    )


def test_the_generator_reads_the_public_contract_relative_to_the_root() -> None:
    command = generate_models.build_command(generate_models.DEFAULT_OUTPUT)
    input_index = command.index("--input")
    assert command[input_index + 1] == "api/openapi-v1.json"
    assert "--openapi-scopes" in command
    assert "--use-operation-id-as-name" in command


def test_the_committed_models_are_current() -> None:
    assert generate_models.DEFAULT_OUTPUT.is_file()
    assert generate_models.is_current() is True
