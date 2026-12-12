from collections.abc import AsyncGenerator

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
# Pool sizing the current engine was built with ((size, overflow, recycle),
# None when built with an explicit poolclass). The app lifespan compares this
# against the DB-loaded Settings after the config snapshot loads and rebuilds
# the engine when they differ: the import-time engine can only see Settings
# defaults, and creating it does not open a connection.
_engine_pool_values: tuple[int, int, int] | None = None


def configure_engine(
    database_url: str | None = None, *, poolclass: type[Pool] | None = None
) -> None:
    """Create/replace the global engine + session factory (tests call this).

    Pool sizing comes from ``Settings`` (``db_pool_size`` /
    ``db_max_overflow`` / ``db_pool_recycle_seconds``, whose defaults match
    the SQLAlchemy QueuePool defaults this previously relied on implicitly).
    Sizing kwargs are only passed for the default QueuePool on Postgres:
    an explicit ``poolclass`` (tests pass ``NullPool``) or a non-Postgres
    dialect would reject size arguments.
    """
    global engine, session_factory, _engine_pool_values
    url = database_url or settings.database_url
    kwargs: dict = {"echo": False, "poolclass": poolclass, "pool_pre_ping": True}
    _engine_pool_values = None
    if poolclass is None and make_url(url).get_dialect().name == "postgresql":
        kwargs.update(
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_recycle=settings.db_pool_recycle_seconds,
        )
        _engine_pool_values = (
            settings.db_pool_size,
            settings.db_max_overflow,
            settings.db_pool_recycle_seconds,
        )
    engine = create_async_engine(url, **kwargs)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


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
    try:
        return create_async_engine(url, echo=False, poolclass=NullPool, pool_pre_ping=True)
    except Exception:  # noqa: BLE001 - fall back to the shared engine
        return None


# Build the process engine from the bootstrap DSN + Settings defaults. This is
# a lazy SQLAlchemy engine: no connection is opened until first use, so
# importing this module never touches the database. The app lifespan may
# rebuild it once DB-loaded pool settings are known.
configure_engine()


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
