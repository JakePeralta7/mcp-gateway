"""Server surface in fresh processes: read-only exposes zero write tools.

Tool registration is process-wide and irreversible, so absence is asserted in
subprocesses rather than depending on test order.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from gateway_admin_mcp import __version__, runtime
from gateway_admin_mcp.allowlist import READ_SPECS, TOOL_SPECS

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FAKE_TOKEN = "mcpapi_fake-token"

SURFACE_SCRIPT = """
import asyncio, json
from gateway_admin_mcp import helpers, runtime
from gateway_admin_mcp.server import load_settings, register_helpers

settings = load_settings()
register_helpers(settings)
tools = asyncio.run(runtime.mcp.list_tools())
print("SURFACE:" + json.dumps(sorted(tool.name for tool in tools)))
"""


def _base_env(**overrides: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("MCP_GATEWAY_")}
    env.update({"MCP_GATEWAY_URL": "https://gateway.invalid", "MCP_GATEWAY_API_TOKEN": FAKE_TOKEN})
    env.update(overrides)
    return env


def _surface(**overrides: str) -> list[str]:
    completed = subprocess.run(
        [sys.executable, "-c", SURFACE_SCRIPT],
        cwd=PROJECT_ROOT,
        env=_base_env(**overrides),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr
    line = next(line for line in completed.stdout.splitlines() if line.startswith("SURFACE:"))
    return json.loads(line.removeprefix("SURFACE:"))


def _run_main(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "from gateway_admin_mcp.server import main; main()"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_read_only_default_exposes_zero_write_tools() -> None:
    names = set(_surface())
    assert names == {spec.name for spec in READ_SPECS}
    assert len(names) == 39


def test_write_mode_registers_every_allowlisted_tool() -> None:
    names = set(_surface(MCP_GATEWAY_READ_ONLY="false", MCP_GATEWAY_TOKEN_WRITE_SCOPE="true"))
    assert names == {spec.name for spec in TOOL_SPECS}
    assert len(names) == 56


def test_read_only_true_wins_over_declared_write_scope() -> None:
    names = set(_surface(MCP_GATEWAY_READ_ONLY="true", MCP_GATEWAY_TOKEN_WRITE_SCOPE="true"))
    assert names == {spec.name for spec in READ_SPECS}


def test_missing_write_scope_fails_closed() -> None:
    names = set(_surface(MCP_GATEWAY_READ_ONLY="false"))
    assert names == {spec.name for spec in READ_SPECS}


def test_missing_url_names_the_variable_and_never_the_token() -> None:
    env = _base_env()
    del env["MCP_GATEWAY_URL"]
    completed = _run_main(env)
    assert completed.returncode != 0
    assert "MCP_GATEWAY_URL is required" in completed.stderr
    assert FAKE_TOKEN not in completed.stderr
    assert FAKE_TOKEN not in completed.stdout


def test_missing_token_names_the_variable() -> None:
    env = _base_env()
    del env["MCP_GATEWAY_API_TOKEN"]
    completed = _run_main(env)
    assert completed.returncode != 0
    assert "MCP_GATEWAY_API_TOKEN is required" in completed.stderr


def test_invalid_timeout_never_echoes_the_token() -> None:
    completed = _run_main(_base_env(MCP_GATEWAY_TIMEOUT="not-a-number"))
    assert completed.returncode != 0
    assert "MCP_GATEWAY_TIMEOUT" in completed.stderr
    assert FAKE_TOKEN not in completed.stderr


def test_server_metadata() -> None:
    assert runtime.mcp.name == "mcp-gateway-admin"
    assert runtime.mcp.version == __version__
