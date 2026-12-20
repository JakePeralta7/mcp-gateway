"""CI parity: the commands in tools/verify.py and the workflows must match.

The check is mechanical and bidirectional: parse the run values out of
.github/workflows/backend.yml and .github/workflows/frontend.yml (inline
values and block scalars), extract the command strings from the COMMANDS
table in tools/verify.py, and require the normalized sets to be equal.
Adding a step to either side without mirroring it in the other therefore
fails this test. Adapted from Dispatch's tests/test_ci_parity.py; the
gateway splits CI into two workflow files, so both are parsed.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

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
    "uv run mypy src",
)

_RUN_LINE = re.compile(r"^(?P<prefix>[ ]*(?:-[ ]+)?)run:(?:[ ]+(?P<value>.*?))?[ ]*$")
_BLOCK_MARKERS = {"|", "|-", "|+", ">", ">-", ">+"}


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _normalized_set(commands: list[str]) -> set[str]:
    return {_normalize(command) for command in commands if _normalize(command)}


def _missing(commands: list[str], available: set[str]) -> list[str]:
    return [command for command in commands if _normalize(command) not in available]


def _missing_required(commands: list[str]) -> list[str]:
    available = _normalized_set(commands)
    return [gate for gate in REQUIRED_BACKEND_COMMANDS if _normalize(gate) not in available]


def _block_scalar(lines: list[str], start: int, parent_indent: int) -> tuple[str, int]:
    collected: list[str] = []
    block_indent: int | None = None
    index = start
    while index < len(lines):
        raw = lines[index]
        if not raw.strip():
            collected.append("")
            index += 1
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if block_indent is None:
            if indent <= parent_indent:
                break
            block_indent = indent
        elif indent < block_indent and indent <= parent_indent:
            break
        collected.append(raw[block_indent:] if indent >= block_indent else raw.strip())
        index += 1
    while collected and not collected[-1]:
        collected.pop()
    return "\n".join(collected), index


def _run_commands(ci_text: str) -> list[str]:
    lines = ci_text.splitlines()
    commands: list[str] = []
    index = 0
    while index < len(lines):
        match = _RUN_LINE.match(lines[index])
        if match is None:
            index += 1
            continue
        value = match.group("value")
        if value is None and "-" not in match.group("prefix"):
            # A bare run: key with no value and no step dash is the job-level
            # defaults.run mapping (frontend.yml sets working-directory
            # there), not a step. Its block is mapping keys, not a command.
            follower = next((line.strip() for line in lines[index + 1 :] if line.strip()), "")
            if follower.startswith(("working-directory:", "shell:")):
                index += 1
                continue
        if value is None or value in _BLOCK_MARKERS:
            block, index = _block_scalar(lines, index + 1, len(match.group("prefix")))
            if block.strip():
                commands.append(block)
        else:
            commands.append(value)
            index += 1
    return commands


def _ci_commands() -> list[str]:
    commands: list[str] = []
    for path in CI_PATHS:
        commands.extend(_run_commands(path.read_text(encoding="utf-8")))
    return commands


def _verify_commands(verify_text: str) -> list[str]:
    """Pull the command string (last element) out of each COMMANDS tuple."""
    tree = ast.parse(verify_text)
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign | ast.Assign):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(t, ast.Name) and t.id == "COMMANDS" for t in targets):
            continue
        value = node.value
        if not isinstance(value, ast.List):
            continue
        commands: list[str] = []
        for entry in value.elts:
            if isinstance(entry, ast.Tuple) and entry.elts:
                last = entry.elts[-1]
                if isinstance(last, ast.Constant) and isinstance(last.value, str):
                    commands.append(last.value)
        return commands
    raise AssertionError("no COMMANDS table found in tools/verify.py")


def test_verify_and_ci_commands_match() -> None:
    ci_commands = _ci_commands()
    verify_commands = _verify_commands(VERIFY_PATH.read_text(encoding="utf-8"))
    assert ci_commands, "parsed no run: commands from the workflows"
    assert verify_commands, "parsed no commands from tools/verify.py"

    ci_set = _normalized_set(ci_commands)
    verify_set = _normalized_set(verify_commands)
    problems: list[str] = []
    for label, commands, available in (
        (
            "in tools/verify.py but missing from .github/workflows/*.yml",
            verify_commands,
            ci_set,
        ),
        (
            "in .github/workflows/*.yml but missing from tools/verify.py",
            ci_commands,
            verify_set,
        ),
    ):
        missing = _missing(commands, available)
        if missing:
            problems.append(label + ":\n" + "\n".join(missing))
    assert not problems, "CI/verify command drift:\n" + "\n".join(problems)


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
    assert _run_commands(sample) == ["first line\n  second line", "third"]


def test_added_ci_command_is_reported_missing() -> None:
    """Demonstrate the red path without mutating the committed workflows."""
    ci_text = CI_PATHS[0].read_text(encoding="utf-8") + "\n      - run: uv run a-brand-new-step\n"
    verify_set = _normalized_set(_verify_commands(VERIFY_PATH.read_text(encoding="utf-8")))
    assert _missing(_run_commands(ci_text), verify_set) == ["uv run a-brand-new-step"]


def test_verify_command_without_ci_step_is_reported_missing() -> None:
    # The client job repeats the root "uv lock --check" as a string with a
    # different cwd; drift exactly one of them, so the expected report stays
    # one entry (the parity check itself is unchanged).
    verify_text = VERIFY_PATH.read_text(encoding="utf-8").replace(
        '"uv lock --check"', '"uv lock --check --brand-new"', 1
    )
    ci_set = _normalized_set(_ci_commands())
    assert _missing(_verify_commands(verify_text), ci_set) == ["uv lock --check --brand-new"]


def test_required_gates_present_in_backend_ci_and_verify() -> None:
    backend_commands = _run_commands(CI_PATHS[0].read_text(encoding="utf-8"))
    verify_commands = _verify_commands(VERIFY_PATH.read_text(encoding="utf-8"))
    problems: list[str] = []
    for label, commands in (
        (".github/workflows/backend.yml", backend_commands),
        ("tools/verify.py", verify_commands),
    ):
        missing = _missing_required(commands)
        if missing:
            problems.append(f"required gates missing from {label}:\n" + "\n".join(missing))
    assert not problems, "required-gate drift:\n" + "\n".join(problems)


def test_required_gate_removal_is_reported_missing() -> None:
    """Demonstrate the red path without mutating the committed files."""
    backend_commands = _run_commands(CI_PATHS[0].read_text(encoding="utf-8"))
    for gate in REQUIRED_BACKEND_COMMANDS:
        reduced = [c for c in backend_commands if _normalize(c) != _normalize(gate)]
        assert _missing_required(reduced) == [gate]
