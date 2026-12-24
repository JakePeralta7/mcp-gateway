"""The model generator is anchored, relative and reproducible."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import generate_models

ROOT = Path(__file__).resolve().parents[3]


def test_paths_are_anchored_to_the_repo_root() -> None:
    assert generate_models.ROOT == ROOT
    assert generate_models.OPENAPI_PATH == ROOT / "contracts" / "openapi-v1.json"
    assert generate_models.DEFAULT_OUTPUT == (
        ROOT / "clients" / "python" / "src" / "mcp_gateway_client" / "models" / "_generated.py"
    )


def test_the_generator_reads_the_public_contract_relative_to_the_root() -> None:
    command = generate_models.build_command(generate_models.DEFAULT_OUTPUT)
    input_index = command.index("--input")
    assert command[input_index + 1] == "contracts/openapi-v1.json"
    assert "--openapi-scopes" in command
    assert "--use-operation-id-as-name" in command


def test_the_committed_models_are_current() -> None:
    assert generate_models.DEFAULT_OUTPUT.is_file()
    assert generate_models.is_current() is True


def test_the_freshness_check_never_writes_next_to_the_shipped_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "models" / "_generated.py"
    output.parent.mkdir()
    output.write_text("committed", encoding="utf-8")
    rendered: list[Path] = []

    def fake_render(path: Path) -> None:
        rendered.append(path)
        path.write_text("fresh", encoding="utf-8")

    monkeypatch.setattr(generate_models, "render", fake_render)
    assert generate_models.is_current(output) is False
    assert rendered and rendered[0].parent != output.parent
    assert [entry.name for entry in output.parent.iterdir()] == ["_generated.py"]
