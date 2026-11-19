from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import Pool

from mcp_gateway.config import settings
from mcp_gateway.db.models import Workspace

engine: AsyncEngine | None = None
session_factory: async_sessionmaker[AsyncSession] | None = None


def configure_engine(
    database_url: str | None = None, *, poolclass: type[Pool] | None = None
) -> None:
    """Create/replace the global engine + session factory (tests call this)."""
    global engine, session_factory
    url = database_url or settings.database_url
    engine = create_async_engine(url, echo=False, poolclass=poolclass)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


configure_engine()


async def init_db() -> None:
    from mcp_gateway.db.migrate import init_schema

    assert engine is not None
    await init_schema(engine)

    # Ensure a workspace always exists so fresh installs are immediately usable.
    assert session_factory is not None
    async with session_factory() as db:
        count = await db.execute(select(func.count(Workspace.id)))
        if count.scalar_one() == 0:
            db.add(Workspace(name="default", slug="default", description="Default workspace"))
            await db.commit()


async def get_session():
    assert session_factory is not None
    async with session_factory() as session:
        yield session
