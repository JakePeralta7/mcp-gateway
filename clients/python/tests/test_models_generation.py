"""The model generator is anchored, relative and reproducible."""

from __future__ import annotations

from pathlib import Path

import pytest
from quoin_devtools import client as shared_client

from scripts import generate_models

ROOT = Path(__file__).resolve().parents[3]


def test_paths_are_anchored_to_the_repo_root() -> None:
    assert generate_models.ROOT == ROOT
    assert generate_models.OPENAPI_PATH == ROOT / "contracts" / "openapi-v1.json"
    assert generate_models.DEFAULT_OUTPUT == (
        ROOT / "clients" / "python" / "src" / "mcp_gateway_client" / "models" / "_generated.py"
    )


def test_the_codegen_config_keeps_the_gateway_model_policy() -> None:
    config = generate_models.CODEGEN_CONFIG
    assert isinstance(config, shared_client.CodegenConfig)
    assert config.root == ROOT
    assert config.input_path == generate_models.OPENAPI_PATH
    assert config.output_path == generate_models.DEFAULT_OUTPUT
    assert "--openapi-scopes" in config.generator_options
    assert "--use-operation-id-as-name" in config.generator_options
    assert config.ruff_line_length == 100
    assert config.ruff_select == "E,W,F,I,UP,B,C4"
    assert config.ruff_ignore == ("E501",)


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

    def fake_render(
        config: shared_client.CodegenConfig, path: Path, *, runner: object = None
    ) -> None:
        del config, runner
        rendered.append(path)
        path.write_text("fresh", encoding="utf-8")

    monkeypatch.setattr(shared_client, "render_generated", fake_render)
    assert generate_models.is_current(output) is False
    assert rendered and rendered[0].parent != output.parent
    assert [entry.name for entry in output.parent.iterdir()] == ["_generated.py"]


def test_check_cli_keeps_output_and_stale_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "_generated.py"
    output.write_text("committed", encoding="utf-8")

    def fake_render(
        config: shared_client.CodegenConfig, path: Path, *, runner: object = None
    ) -> None:
        del config, runner
        path.write_text("fresh", encoding="utf-8")

    monkeypatch.setattr(shared_client, "render_generated", fake_render)
    assert generate_models.main(["--output", str(output), "--check"]) == 1
    stale = capsys.readouterr()
    assert stale.out == ""
    assert (
        stale.err
        == f"{output} is stale (regenerate with the repository's generate_models script)\n"
    )

    output.write_text("fresh", encoding="utf-8")
    assert generate_models.main(["--output", str(output), "--check"]) == 0
    current = capsys.readouterr()
    assert current.err == ""
    assert current.out == f"{output} is current.\n"


def test_help_uses_the_shared_generic_description(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        generate_models.main(["--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    assert "Generate deterministic wire models from an OpenAPI snapshot." in help_text
    assert "--output" in help_text
    assert "--check" in help_text
