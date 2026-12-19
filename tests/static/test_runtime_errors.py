"""Ratchet for the container-runtime exception hierarchy.

Every container-runtime failure shares :class:`ContainerRuntimeError` and
declares a stable diagnostic ``code``. The manager classifies failures by
type; a new subclass that the manager does not map silently degrades its
diagnostic to ``run_failed``. These tests fail when that happens.
"""

from __future__ import annotations

import inspect
import re

import pytest

import mcp_gateway.mcps.runtime.base as runtime_base
from mcp_gateway.mcps.attempt_diagnostics import diagnostic_for_exception
from mcp_gateway.mcps.runtime.base import (
    ContainerConfig,
    ContainerRuntimeError,
    ContainerRuntimeTimeout,
    ContainerStartFailed,
    ImageNotAvailable,
    ImagePullFailed,
    McpEndpointNotReady,
)

RUNTIME_FAILURES = (
    ImageNotAvailable,
    ImagePullFailed,
    ContainerStartFailed,
    McpEndpointNotReady,
    ContainerRuntimeTimeout,
)

EXPECTED_CODES = {
    ImageNotAvailable: "image_not_found",
    ImagePullFailed: "image_pull_failed",
    ContainerStartFailed: "container_start_failed",
    McpEndpointNotReady: "container_not_ready",
    ContainerRuntimeTimeout: "runtime_timeout",
}

_SNAKE_CASE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")


def _concrete_subclasses() -> list[type[ContainerRuntimeError]]:
    """Every subclass of the base defined in the runtime base module."""
    found: set[type[ContainerRuntimeError]] = set()
    pending = list(ContainerRuntimeError.__subclasses__())
    while pending:
        cls = pending.pop()
        if cls in found:
            continue
        if cls.__module__ == runtime_base.__name__:
            found.add(cls)
        pending.extend(cls.__subclasses__())
    return sorted(found, key=lambda cls: cls.__name__)


def test_all_runtime_failures_share_the_base() -> None:
    for cls in RUNTIME_FAILURES:
        assert issubclass(cls, ContainerRuntimeError)
        assert issubclass(cls, Exception)


def test_codes_are_unique_and_stable() -> None:
    assert ContainerRuntimeError.code == "runtime_error"
    for cls in RUNTIME_FAILURES:
        assert cls.code == EXPECTED_CODES[cls], cls.__name__

    codes = [cls.code for cls in RUNTIME_FAILURES]
    assert all(codes), "every runtime failure needs a non-empty code"
    assert all(_SNAKE_CASE.fullmatch(code) for code in codes), codes
    assert len(codes) == len(set(codes)), f"duplicate codes: {codes}"


def test_base_catch_covers_every_subclass() -> None:
    for cls in RUNTIME_FAILURES:
        with pytest.raises(ContainerRuntimeError):
            raise cls("boom")


def test_every_subclass_has_a_manager_diagnostic() -> None:
    cfg = ContainerConfig(image="example.com/test/mcp")
    subclasses = _concrete_subclasses()
    assert set(RUNTIME_FAILURES) <= set(subclasses)
    for cls in subclasses:
        diagnostic = diagnostic_for_exception(cls("boom"), cfg, "connect")
        assert diagnostic.code == cls.code, (
            f"{cls.__name__} maps to {diagnostic.code!r}, expected {cls.code!r}"
        )


def test_runtime_exception_classes_are_all_classified() -> None:
    stray = [
        name
        for name, member in inspect.getmembers(runtime_base, inspect.isclass)
        if member.__module__ == runtime_base.__name__
        and issubclass(member, Exception)
        and not issubclass(member, ContainerRuntimeError)
    ]
    assert stray == []
