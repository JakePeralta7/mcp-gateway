"""Database retry utilities with exponential backoff and jitter."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from sqlalchemy.exc import DBAPIError, OperationalError

logger = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_SQLSTATES = {
    "40P01",
    "40P02",
    "40001",
    "08006",
    "08001",
    "08004",
    "53300",
    "53400",
    "54000",
    "57P01",
    "57P02",
    "57P03",
}


def _get_sqlstate(exc: Exception) -> str | None:
    if isinstance(exc, (DBAPIError, OperationalError)) and exc.orig is not None:
        return getattr(exc.orig, "sqlstate", None)
    return None


async def is_retryable(exc: Exception) -> bool:
    """Return True if the error might succeed on retry."""
    if isinstance(exc, (asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    sqlstate = _get_sqlstate(exc)
    if sqlstate and sqlstate in RETRYABLE_SQLSTATES:
        return True
    return False


async def get_retry_config(db: Any | None = None) -> dict[str, Any]:
    """Get retry configuration from AppSetting table or use defaults."""
    defaults = {
        "max_attempts": 3,
        "base_delay_ms": 100,
        "max_delay_ms": 5000,
    }
    if db is None:
        return defaults

    try:
        from sqlalchemy import select

        from mcp_gateway.db.models import AppSetting

        settings = {}
        for key in ("db_retry_max_attempts", "db_retry_base_delay_ms", "db_retry_max_delay_ms"):
            row = await db.execute(select(AppSetting).where(AppSetting.key == key))
            setting = row.scalar_one_or_none()
            if setting:
                settings[key] = int(setting.value)

        return {
            "max_attempts": settings.get("db_retry_max_attempts", defaults["max_attempts"]),
            "base_delay_ms": settings.get("db_retry_base_delay_ms", defaults["base_delay_ms"]),
            "max_delay_ms": settings.get("db_retry_max_delay_ms", defaults["max_delay_ms"]),
        }
    except Exception:
        logger.debug("Failed to load retry config from DB, using defaults")
        return defaults


async def execute_with_retry(
    async_func: Callable[[], Awaitable[T]],
    *,
    db: Any | None = None,
    db_factory: Callable[[], Any] | None = None,
    max_attempts: int | None = None,
    base_delay_ms: int | None = None,
    max_delay_ms: int | None = None,
    operation_name: str = "database operation",
) -> T:
    """Execute a function with exponential backoff retry for transient failures.

    Args:
        async_func: Async function to execute
        db: Optional DB session for loading config from AppSetting
        db_factory: Optional session factory used to load config when the
            operation manages its own short-lived sessions (``db`` is None)
        max_attempts: Override max retry attempts
        base_delay_ms: Override base delay in milliseconds
        max_delay_ms: Override max delay in milliseconds
        operation_name: Name for logging

    Returns:
        Result of async_func

    Raises:
        The last exception if all retries exhausted
    """
    defaults = {"max_attempts": 3, "base_delay_ms": 100, "max_delay_ms": 5000}
    config: dict[str, Any] = defaults
    if max_attempts is None or base_delay_ms is None or max_delay_ms is None:
        if db is not None:
            config = await get_retry_config(db)
        elif db_factory is not None:
            try:
                async with db_factory() as session:
                    config = await get_retry_config(session)
            except Exception:
                logger.debug("Failed to load retry config via db_factory, using defaults")

    resolved_max_attempts = max_attempts if max_attempts is not None else config["max_attempts"]
    resolved_base_delay_ms = (
        base_delay_ms if base_delay_ms is not None else config["base_delay_ms"]
    )
    resolved_max_delay_ms = max_delay_ms if max_delay_ms is not None else config["max_delay_ms"]

    last_exc: Exception | None = None
    for attempt in range(resolved_max_attempts):
        try:
            return await async_func()
        except Exception as exc:
            last_exc = exc
            if not await is_retryable(exc) or attempt == resolved_max_attempts - 1:
                logger.debug(
                    "Non-retryable error or max retries reached for %s: %s",
                    operation_name,
                    exc,
                )
                raise

            delay_ms = min(resolved_base_delay_ms * (2 ** attempt), resolved_max_delay_ms)
            jitter_ms = random.uniform(0, delay_ms * 0.1)
            total_delay_ms = delay_ms + jitter_ms

            logger.warning(
                "Retryable error in %s (attempt %d/%d): %s. Retrying in %.2fms",
                operation_name,
                attempt + 1,
                resolved_max_attempts,
                exc,
                total_delay_ms,
            )
            await asyncio.sleep(total_delay_ms / 1000)

    # Should not reach here, but satisfies type checker
    assert last_exc is not None
    raise last_exc


async def run_with_fresh_session(
    factory: Callable[[], Any],
    fn: Callable[[Any], Awaitable[T]],
    *,
    operation_name: str = "database operation",
    max_attempts: int | None = None,
    base_delay_ms: int | None = None,
    max_delay_ms: int | None = None,
) -> T:
    """Run ``fn`` against a fresh session on every retry attempt.

    The session is opened inside the retried operation so a connection failure
    anywhere in ``fn`` is retried with a brand-new connection, matching the
    previous ``async with factory()`` + ``execute_with_retry`` pattern.
    """

    async def _operation() -> T:
        async with factory() as db:
            return await fn(db)

    return await execute_with_retry(
        _operation,
        db=None,
        db_factory=factory,
        max_attempts=max_attempts,
        base_delay_ms=base_delay_ms,
        max_delay_ms=max_delay_ms,
        operation_name=operation_name,
    )