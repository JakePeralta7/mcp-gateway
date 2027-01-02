"""Shared test bootstrap for service-free collection.

``app.config`` loads and validates the bootstrap environment at import
time, and test modules import it at collection -- before any fixture runs. A
clean CI checkout has no bootstrap env vars, so collection would fail with
``SecretsError``. This conftest is imported before the test modules under
``tests/``, so it provides throwaway env values (dummy master key, unreachable
DSN) -- but only for variables not already set. The service-free tests never
connect to the database the DSN names; the e2e conftest installs its own
bootstrap env for the suites that do.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

import pytest

_DUMMY_DSN = "postgresql+asyncpg://gateway:gateway@127.0.0.1:5432/gateway"
_DUMMY_MASTER_KEY = base64.b64encode(b"0" * 32).decode("ascii")
_SUITE_HEALTH_CONFIG = (
    Path(__file__).resolve().parents[1] / "docs" / "development" / "suite-health.json"
)
_SESSION_STARTED = time.monotonic()


def _is_static_suite(config: pytest.Config) -> bool:
    positional = [str(argument) for argument in config.args if not str(argument).startswith("-")]
    if not positional:
        return False
    return all(
        argument == "tests/static" or argument.startswith("tests/static/")
        for argument in positional
    )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Enforce the ADR 0023 static-suite runtime budget on a green run.

    The budget lives in docs/development/suite-health.json and is also validated
    against the recorded baseline and CI job timeout by
    scripts/check_suite_health.py; a red run keeps its own failure status.
    """
    if exitstatus != 0 or not _is_static_suite(session.config):
        return
    try:
        config = json.loads(_SUITE_HEALTH_CONFIG.read_text(encoding="utf-8"))
        budget = config["ratchets"]["runtime_budget_seconds"]["tests/static"]
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(f"\nSUITE HEALTH: cannot read static runtime budget: {error}", file=sys.stderr)
        session.exitstatus = 1
        return
    elapsed = time.monotonic() - _SESSION_STARTED
    print(f"\nStatic suite runtime: {elapsed:.1f}s (budget {budget}s)", flush=True)
    if elapsed > budget:
        print(
            f"SUITE HEALTH: tests/static exceeded its runtime budget: {elapsed:.1f}s > {budget}s "
            "(move slow tests to the nightly lane or raise the ADR 0023 budget with a baseline)",
            file=sys.stderr,
        )
        session.exitstatus = 1


def _ensure_bootstrap_env() -> None:
    if not os.environ.get("MCP_GATEWAY_DATABASE_URL"):
        os.environ["MCP_GATEWAY_DATABASE_URL"] = _DUMMY_DSN
    if not os.environ.get("MCP_GATEWAY_MASTER_KEY"):
        os.environ["MCP_GATEWAY_MASTER_KEY"] = _DUMMY_MASTER_KEY


_ensure_bootstrap_env()
