"""db package import boundary and explicit engine setup (XAPP-07 F8).

Service-free: no DB, Docker or network. Subprocesses prove that importing a
pure db module in a clean environment neither reads the bootstrap env nor
builds an engine; the unit cases pin the explicit setup helper.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = _REPO_ROOT / "src"
_BOOTSTRAP_VARS = ("MCP_GATEWAY_DATABASE_URL", "MCP_GATEWAY_MASTER_KEY")
_DUMMY_ENV = {
    "MCP_GATEWAY_DATABASE_URL": "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway",
    "MCP_GATEWAY_MASTER_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
}


def _env(**overrides: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in _BOOTSTRAP_VARS}
    env["PYTHONPATH"] = str(_SRC)
    env.update(overrides)
    return env


def _run(code: str, *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_db_models_import_is_service_free_and_config_free() -> None:
    result = _run(
        "import sys; import mcp_gateway.db.models; "
        "print('config' if 'mcp_gateway.config' in sys.modules else 'clean', "
        "'session' if 'mcp_gateway.db.session' in sys.modules else 'no-session')",
        env=_env(),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "clean no-session"


def test_session_import_does_not_build_the_engine() -> None:
    result = _run(
        "from mcp_gateway.db import session; "
        "print(session.engine is None, session.session_factory is None)",
        env=_env(**_DUMMY_ENV),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True True"


def test_db_package_keeps_only_the_model_base() -> None:
    import mcp_gateway.db as db

    assert db.__all__ == ["Base"]
    assert not hasattr(db, "engine")
    assert not hasattr(db, "session_factory")
    assert not hasattr(db, "init_db")


def test_ensure_engine_configured_builds_only_when_missing(monkeypatch) -> None:
    from mcp_gateway.db import session as db_session

    calls: list[None] = []

    def fake_configure(*_args: object, **_kwargs: object) -> None:
        calls.append(None)

    monkeypatch.setattr(db_session, "configure_engine", fake_configure)
    monkeypatch.setattr(db_session, "engine", None)
    db_session.ensure_engine_configured()
    assert len(calls) == 1
    monkeypatch.setattr(db_session, "engine", SimpleNamespace())
    db_session.ensure_engine_configured()
    assert len(calls) == 1
