"""Env-file cleanup must be scoped to the launch that created it."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from mcp_gateway.mcps.connection import StdioMcpConnection
from mcp_gateway.mcps.runtime.base import ContainerConfig


class _FakeRuntime:
    def __init__(self, paths: list[Path]) -> None:
        self._paths = list(paths)
        self.cleaned: list[list[Path]] = []

    async def remove(self, name: str) -> None:
        return None

    def run_argv(self, cfg: ContainerConfig, name: str) -> list[str]:
        return ["docker", "run", "--env-file", str(self._paths.pop(0))]

    async def cleanup_env_files(self, paths=None) -> None:
        assert paths is not None, "single-launch cleanup must never clear all pending files"
        self.cleaned.append([Path(p) for p in paths])
        for path in paths:
            Path(path).unlink(missing_ok=True)  # noqa: ASYNC240 - test cleanup


def _config() -> ContainerConfig:
    return ContainerConfig(image="echo", env={"MCP_SECRET": "do-not-duplicate"})


async def test_sibling_launch_env_file_survives_cleanup(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first.env"
    second = tmp_path / "second.env"
    first.write_text("MCP_SECRET=first\n", encoding="utf-8")
    second.write_text("MCP_SECRET=second\n", encoding="utf-8")
    params_seen: list = []

    @asynccontextmanager
    async def _fake_stdio(params):
        params_seen.append(params)
        yield ("read", "write")

    monkeypatch.setattr("mcp_gateway.mcps.connection.stdio_client", _fake_stdio)
    runtime = _FakeRuntime([first, second])

    async with StdioMcpConnection(runtime, _config(), "mcp-a")._open_transport():
        pass
    assert not first.exists()
    assert second.exists()  # a concurrent launch's env file survived

    async with StdioMcpConnection(runtime, _config(), "mcp-b")._open_transport():
        pass
    assert not second.exists()

    assert runtime.cleaned == [[first], [second]]
    assert all("MCP_SECRET" not in params.env for params in params_seen)


async def test_failed_launch_cleans_its_env_file(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "failed.env"
    env_file.write_text("MCP_SECRET=value\n", encoding="utf-8")

    @asynccontextmanager
    async def _failing_stdio(params):
        raise RuntimeError("docker run failed")
        yield  # pragma: no cover - keeps this an async context manager

    monkeypatch.setattr("mcp_gateway.mcps.connection.stdio_client", _failing_stdio)
    runtime = _FakeRuntime([env_file])

    with pytest.raises(RuntimeError, match="docker run failed"):
        async with StdioMcpConnection(runtime, _config(), "mcp-fail")._open_transport():
            pass

    assert not env_file.exists()
    assert runtime.cleaned == [[env_file]]
