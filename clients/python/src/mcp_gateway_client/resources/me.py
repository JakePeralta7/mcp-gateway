"""``me`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult

__all__ = ["MeResource"]


class MeResource:
    """Typed wrappers for the ``me.*`` operations."""

    operation_ids: tuple[str, ...] = ("getMe",)

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def get(self) -> OperationResult:
        """The authenticated principal (``getMe``)."""
        return self._execute("getMe")
