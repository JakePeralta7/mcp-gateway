from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import func, make_url, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, Pool

from mcp_gateway.config import settings
from mcp_gateway.db.models import Workspace

engine: AsyncEngine | None = None
session_factory: async_sessionmaker[AsyncSession] | None = None
# Pool sizing the current engine was built with ((size, overflow, recycle,
# timeout, statement_timeout_ms), None when built with an explicit
# poolclass). The app lifespan compares this against the DB-loaded Settings
# after the config snapshot loads and rebuilds the engine when they differ:
# the engine configured at startup can only see Settings defaults, and
# creating it does not open a connection.
_engine_pool_values: tuple[int, int, int, int, int] | None = None


def _pg_statement_timeout_connect_args(statement_timeout_ms: int) -> dict[str, Any]:
    """asyncpg startup server_settings pinning statement_timeout per connection.

    The value is ALWAYS transmitted, including '0': omitting the startup
    parameter would inherit any server-global statement_timeout
    (postgresql.conf / ALTER SYSTEM), which could cancel long migration DDL,
    an advisory-lock wait, or an idle LISTEN connection despite the caller
    passing 0 (the Dispatch T64a omission lesson).
    """
    return {"server_settings": {"statement_timeout": str(statement_timeout_ms)}}


def engine_kwargs(
    url: str,
    *,
    poolclass: type[Pool] | None = None,
    statement_timeout_ms: int | None = None,
) -> dict[str, Any]:
    """Explicit ``create_async_engine`` kwargs (EAB-7 engine-kwargs helper).

    The single owner of the pool shape: the main engine, the LISTEN engine and
    the migration engine all derive from here. Sizing comes from Settings and
    is only passed for the default QueuePool on Postgres; an explicit
    poolclass (NullPool) rejects size arguments. statement_timeout is
    transmitted for the main pool (Settings value) and, when explicitly
    given, for transient roles too (0 for LISTEN/migration).
    """
    kwargs: dict[str, Any] = {
        "echo": False,
        "poolclass": poolclass,
        "pool_pre_ping": True,
    }
    if make_url(url).get_dialect().name != "postgresql":
        return kwargs
    if poolclass is None:
        kwargs.update(
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_recycle=settings.db_pool_recycle_seconds,
            pool_timeout=settings.db_pool_timeout_seconds,
        )
        timeout = (
            settings.db_statement_timeout_ms
            if statement_timeout_ms is None
            else statement_timeout_ms
        )
        kwargs["connect_args"] = _pg_statement_timeout_connect_args(timeout)
    elif statement_timeout_ms is not None:
        kwargs["connect_args"] = _pg_statement_timeout_connect_args(statement_timeout_ms)
    return kwargs


def configure_engine(
    database_url: str | None = None, *, poolclass: type[Pool] | None = None
) -> None:
    """Create/replace the global engine + session factory (tests call this).

    Pool sizing comes from Settings (db_pool_size / db_max_overflow /
    db_pool_recycle_seconds / db_pool_timeout_seconds /
    db_statement_timeout_ms), all explicit (no SQLAlchemy defaults).
    Sizing kwargs are only passed for the default QueuePool on Postgres:
    an explicit poolclass (tests pass NullPool) or a non-Postgres dialect
    would reject size arguments, so those engines keep their previous
    shape (test-only disposition).
    """
    global engine, session_factory, _engine_pool_values
    url = database_url or settings.database_url
    kwargs = engine_kwargs(url, poolclass=poolclass)
    _engine_pool_values = None
    if poolclass is None and make_url(url).get_dialect().name == "postgresql":
        _engine_pool_values = (
            settings.db_pool_size,
            settings.db_max_overflow,
            settings.db_pool_recycle_seconds,
            settings.db_pool_timeout_seconds,
            settings.db_statement_timeout_ms,
        )
    engine = create_async_engine(url, **kwargs)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def ensure_engine_configured() -> None:
    """Build the process engine once at an explicit lifecycle entrypoint.

    Importing this module (or any ``mcp_gateway.db`` submodule) must not create
    an engine as a side effect: the serving preload, ``create_app``, the
    operator CLI and tests call this instead. An engine a caller or test has
    already configured is left untouched.
    """
    if engine is None:
        configure_engine()


def pool_reconfigure_pending() -> bool:
    """True when DB-loaded pool settings differ from the current engine's.

    Only QueuePool engines built from Settings participate; engines with an
    explicit ``poolclass`` (tests pass ``NullPool``) are never rebuilt.
    """
    if _engine_pool_values is None:
        return False
    return _engine_pool_values != (
        settings.db_pool_size,
        settings.db_max_overflow,
        settings.db_pool_recycle_seconds,
        settings.db_pool_timeout_seconds,
        settings.db_statement_timeout_ms,
    )


def make_listen_engine(source: object) -> AsyncEngine | None:
    """Build a dedicated ``NullPool`` engine for long-lived LISTEN connections.

    Derived from ``source`` (the main engine or a URL). LISTEN connections
    are held for the process life, so borrowing them from the main pool
    would permanently drain it (one held connection per notifier); a
    NullPool engine keeps them isolated — poll connections are short-lived
    and simply open a fresh connection each time. Returns ``None`` when no
    URL can be derived (e.g. a fake engine in tests), in which case the
    caller should fall back to the engine it was given. The caller owns the
    returned engine and must dispose it on shutdown.
    """
    url = getattr(source, "url", None)
    if url is None and isinstance(source, str):
        url = source
    if url is None:
        return None
    # LISTEN role: statement_timeout is always transmitted as '0' (an idle
    # listener must never be cancelled, and a server-global default must not
    # re-enable it). Non-Postgres dialects reject server_settings, which the
    # shared helper already handles.
    kwargs = engine_kwargs(url, poolclass=NullPool, statement_timeout_ms=0)
    try:
        return create_async_engine(url, **kwargs)
    except Exception:  # noqa: BLE001 - fall back to the shared engine
        return None


def make_migration_engine(source: object) -> AsyncEngine | None:
    """Build a dedicated NullPool engine for the startup migration role.

    Derived from source exactly like make_listen_engine. The migration role
    always transmits statement_timeout='0': DDL and the session
    advisory-lock wait (another replica may be mid-upgrade) can
    legitimately exceed the main pool's per-statement timeout, and must
    never be cancelled mid-upgrade. NullPool keeps the role transient: the
    lock connection plus the upgrade connection are the only migration
    connections (2 per replica, startup only; the caller owns the engine and
    disposes it). Returns None when no URL can be derived (e.g. a fake
    engine in tests), in which case the caller falls back to its engine.
    """
    url = getattr(source, "url", None)
    if url is None and isinstance(source, str):
        url = source
    if url is None:
        return None
    kwargs = engine_kwargs(url, poolclass=NullPool, statement_timeout_ms=0)
    try:
        return create_async_engine(url, **kwargs)
    except Exception:  # noqa: BLE001 - fall back to the caller's engine
        return None


async def init_db() -> None:
    from mcp_gateway.db.migrate import init_schema

    if engine is None:
        raise RuntimeError("engine is not configured")
    await init_schema(engine)

    # Ensure a workspace always exists so fresh installs are immediately usable.
    if session_factory is None:
        raise RuntimeError("session_factory is not configured")
    async with session_factory() as db:
        count = await db.execute(select(func.count(Workspace.id)))
        if count.scalar_one() == 0:
            db.add(Workspace(name="default", slug="default", description="Default workspace"))
            await db.commit()


async def get_session() -> AsyncGenerator[AsyncSession]:
    if session_factory is None:
        raise RuntimeError("session_factory is not configured")
    async with session_factory() as session:
        yield session
