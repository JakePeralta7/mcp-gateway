"""CI parity: the commands in tools/verify.py and the workflows must match.

Workflow/job/step parsing and command comparison come from the exact-pinned
``quoin_devtools.ci_parity`` package. This file keeps the gateway's host
invariants: the bidirectional parity gate (including working directories and
the separate backend/frontend workflows), exact-sequence checks for the
standalone project jobs, required-gate pins and mutation-proof red paths.
"""

from __future__ import annotations

import re
from pathlib import Path

from quoin_devtools.ci_parity import (
    WorkflowStep,
    assert_ci_parity,
    check_ci_parity,
    extract_commands_ast,
    missing_required,
    normalize_command,
    normalize_cwd,
    parse_workflow_commands,
    parse_workflow_steps,
)

ROOT = Path(__file__).resolve().parents[2]
CI_PATHS = (
    ROOT / ".github" / "workflows" / "backend.yml",
    ROOT / ".github" / "workflows" / "frontend.yml",
)
VERIFY_PATH = ROOT / "tools" / "verify.py"

# Gates that must never disappear from both sides at once: the set-equality
# parity test below cannot notice a command removed from CI *and*
# tools/verify.py together, so these are pinned by name (the Ampy3
# test_ci_integrity pattern). Mirrors the backend job in backend.yml.
REQUIRED_BACKEND_COMMANDS = (
    "uv run ruff format --check .",
    "uv lock --check",
    "uv run mypy app",
)

# The e2e jobs need ClickHouse and the Docker container runtime in addition to
# Postgres, which tools/verify.py does not provision. Their steps are
# explicitly named so the parity check excludes only those known CI-only
# steps; tests/static/test_ci_integrity.py pins their presence and config.
CI_ONLY_STEP_NAMES = frozenset(
    {
        "Pre-pull e2e catalog images",
        "Run e2e tests (CI services)",
        "Install PostgreSQL 19 client tools",
        "Run real-PG backup/restore round-trip",
    }
)

_JOB_KEY = re.compile(r"^  (?P<name>[A-Za-z0-9_-]+):[ ]*$")


def _normalized_commands(commands: list[str]) -> list[str]:
    return [normalize_command(command) for command in commands]


def _verify_steps() -> list[WorkflowStep]:
    return extract_commands_ast(VERIFY_PATH.read_text(encoding="utf-8"))


def _expected_commands(cwd: str | None) -> list[str]:
    target = "" if cwd is None else normalize_cwd(cwd)
    return [step.command for step in _verify_steps() if step.cwd == target]


def _job_commands(ci_text: str, job: str) -> list[str]:
    return [step.command for step in parse_workflow_steps(ci_text) if step.job == job]


def _backend_jobs() -> dict[str, list[str]]:
    jobs: dict[str, list[str]] = {}
    for step in parse_workflow_steps(CI_PATHS[0].read_text(encoding="utf-8")):
        assert step.job is not None
        jobs.setdefault(step.job, []).append(step.command)
    return jobs


def test_verify_and_ci_commands_match() -> None:
    ci_commands = [
        command
        for path in CI_PATHS
        for command in parse_workflow_commands(path.read_text(encoding="utf-8"))
    ]
    verify_steps = _verify_steps()
    assert ci_commands, "parsed no run: commands from the workflows"
    assert verify_steps, "parsed no commands from tools/verify.py"

    report = assert_ci_parity(CI_PATHS, VERIFY_PATH, exclude_names=CI_ONLY_STEP_NAMES)
    assert report.ok


def test_python_client_job_matches_verify_command_for_command() -> None:
    # Exact sequence, so removing or duplicating one step is noticed even when
    # the same command string still exists elsewhere (the root job repeats
    # several of them).
    expected = _normalized_commands(_expected_commands("clients/python"))
    assert expected
    assert _normalized_commands(_backend_jobs()["python-client"]) == expected


def test_gateway_admin_mcp_job_matches_verify_command_for_command() -> None:
    # Same exact-sequence check as the client job: the admin MCP is a separate
    # uv project, so its commands repeat root ones with a different cwd.
    expected = _normalized_commands(_expected_commands("mcp/gateway-admin-mcp"))
    assert expected
    assert _normalized_commands(_backend_jobs()["gateway-admin-mcp"]) == expected


def test_static_and_migration_jobs_match_verify_command_for_command() -> None:
    jobs = _backend_jobs()
    root = _expected_commands(None)
    assert _normalized_commands(jobs["static"]) == _normalized_commands(root[:9])
    assert _normalized_commands(jobs["migrations"]) == _normalized_commands(
        ["uv sync --frozen", "uv run pytest tests/e2e/test_migrations.py -q"]
    )


def test_workflow_defaults_working_directory_is_parsed() -> None:
    frontend_steps = parse_workflow_steps(CI_PATHS[1].read_text(encoding="utf-8"))
    assert frontend_steps
    assert {step.cwd for step in frontend_steps} == {"web"}
    backend_cwds: dict[str, set[str]] = {}
    for step in parse_workflow_steps(CI_PATHS[0].read_text(encoding="utf-8")):
        assert step.job is not None
        backend_cwds.setdefault(step.job, set()).add(step.cwd)
    assert backend_cwds["static"] == {""}
    assert backend_cwds["python-client"] == {"clients/python"}
    assert backend_cwds["gateway-admin-mcp"] == {"mcp/gateway-admin-mcp"}
    assert backend_cwds["migrations"] == {""}
    assert backend_cwds["backup-restore"] == {""}
    assert {
        "clients/python",
        "mcp/gateway-admin-mcp",
        "web",
    } <= {step.cwd for step in _verify_steps()}


def _job_bounds(lines: list[str], job: str) -> tuple[int, int]:
    jobs_start = next(index for index, line in enumerate(lines) if line.rstrip() == "jobs:")
    start = next(
        index
        for index in range(jobs_start + 1, len(lines))
        if (match := _JOB_KEY.match(lines[index])) is not None and match.group("name") == job
    )
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if _JOB_KEY.match(lines[index]) is not None
        ),
        len(lines),
    )
    return start, end


def _drop_from_job(ci_text: str, job: str, command: str) -> str:
    lines = ci_text.splitlines()
    start, end = _job_bounds(lines, job)
    wanted = re.compile(r"^\s*- run: " + re.escape(command) + r"\s*$")
    for index in range(start, end):
        if wanted.match(lines[index]):
            del lines[index]
            return "\n".join(lines) + "\n"
    raise AssertionError(f"{command!r} not found in job {job!r}")


def _duplicate_in_job(ci_text: str, job: str, command: str) -> str:
    lines = ci_text.splitlines()
    start, end = _job_bounds(lines, job)
    wanted = re.compile(r"^\s*- run: " + re.escape(command) + r"\s*$")
    for index in range(start, end):
        if wanted.match(lines[index]):
            indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())]
            lines.insert(index + 1, f"{indent}- run: {command}")
            return "\n".join(lines) + "\n"
    raise AssertionError(f"{command!r} not found in job {job!r}")


def test_removing_one_duplicated_client_step_is_detected() -> None:
    text = CI_PATHS[0].read_text(encoding="utf-8")
    modified = _drop_from_job(text, "python-client", "uv run mypy src")
    actual = _normalized_commands(_job_commands(modified, "python-client"))
    expected = _normalized_commands(_expected_commands("clients/python"))
    assert actual != expected
    assert actual.count("uv run mypy src") == expected.count("uv run mypy src") - 1
    # The old whole-workflow set comparison could not see this: the root
    # static job still contains the same command string.
    assert {normalize_command(command) for command in parse_workflow_commands(modified)} == {
        normalize_command(command) for command in parse_workflow_commands(text)
    }


def test_adding_a_duplicated_client_step_is_detected() -> None:
    text = CI_PATHS[0].read_text(encoding="utf-8")
    modified = _duplicate_in_job(text, "python-client", "uv run mypy src")
    actual = _normalized_commands(_job_commands(modified, "python-client"))
    expected = _normalized_commands(_expected_commands("clients/python"))
    assert actual != expected
    assert actual.count("uv run mypy src") == expected.count("uv run mypy src") + 1
    assert set(actual) == set(expected)


def test_parser_handles_multiline_block_scalars() -> None:
    sample = (
        "jobs:\n"
        "  x:\n"
        "    steps:\n"
        "      - run: |\n"
        "          first line\n"
        "            second line\n"
        "      - run: third\n"
    )
    assert parse_workflow_commands(sample) == ["first line\n  second line", "third"]


def test_added_ci_command_is_reported_missing(tmp_path: Path) -> None:
    """Demonstrate the red path without mutating the committed workflows."""
    mutated = tmp_path / "backend.yml"
    mutated.write_text(
        CI_PATHS[0].read_text(encoding="utf-8") + "\n      - run: uv run a-brand-new-step\n",
        encoding="utf-8",
    )
    report = check_ci_parity([mutated, CI_PATHS[1]], VERIFY_PATH, exclude_names=CI_ONLY_STEP_NAMES)
    assert not report.ok
    assert [step.command for step in report.missing_in_verify] == ["uv run a-brand-new-step"]
    assert report.missing_in_workflow == ()


def test_verify_command_without_ci_step_is_reported_missing(tmp_path: Path) -> None:
    # The client job repeats the root "uv lock --check" as a string with a
    # different cwd; drift exactly one of them, so the expected report stays
    # one entry (the parity check itself is unchanged).
    original = VERIFY_PATH.read_text(encoding="utf-8")
    assert '"uv lock --check"' in original
    mutated = tmp_path / "verify.py"
    mutated.write_text(
        original.replace('"uv lock --check"', '"uv lock --check --brand-new"', 1),
        encoding="utf-8",
    )
    report = check_ci_parity(CI_PATHS, mutated, exclude_names=CI_ONLY_STEP_NAMES)
    assert not report.ok
    assert [step.command for step in report.missing_in_workflow] == ["uv lock --check --brand-new"]


def test_required_gates_present_in_backend_ci_and_verify() -> None:
    backend_commands = parse_workflow_commands(CI_PATHS[0].read_text(encoding="utf-8"))
    verify_commands = [step.command for step in _verify_steps()]
    problems: list[str] = []
    for label, commands in (
        (".github/workflows/backend.yml", backend_commands),
        ("tools/verify.py", verify_commands),
    ):
        missing = missing_required(commands, REQUIRED_BACKEND_COMMANDS)
        if missing:
            problems.append(f"required gates missing from {label}:\n" + "\n".join(missing))
    assert not problems, "required-gate drift:\n" + "\n".join(problems)


def test_required_gate_removal_is_reported_missing() -> None:
    """Demonstrate the red path without mutating the committed files."""
    backend_commands = parse_workflow_commands(CI_PATHS[0].read_text(encoding="utf-8"))
    for gate in REQUIRED_BACKEND_COMMANDS:
        reduced = [
            command
            for command in backend_commands
            if normalize_command(command) != normalize_command(gate)
        ]
        assert missing_required(reduced, REQUIRED_BACKEND_COMMANDS) == [gate]


def test_ci_only_exclusions_are_live_named_workflow_steps() -> None:
    named = {
        step.name
        for path in CI_PATHS
        for step in parse_workflow_steps(path.read_text(encoding="utf-8"))
        if step.name is not None
    }
    assert CI_ONLY_STEP_NAMES
    assert CI_ONLY_STEP_NAMES <= named, sorted(CI_ONLY_STEP_NAMES - named)
