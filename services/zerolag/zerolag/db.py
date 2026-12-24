from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def import_all_models() -> None:
    """Import every ORM module so Base.metadata is complete. Later tasks extend this."""
    import zerolag.accounts.models
    import zerolag.agents.models
    import zerolag.assistant.models
    import zerolag.autonomy.models
    import zerolag.browser.models
    import zerolag.builder.models
    import zerolag.connections.models
    import zerolag.employees.models
    import zerolag.feedback.models
    import zerolag.generate.models
    import zerolag.handoffs.models
    import zerolag.improve.models
    import zerolag.memory.models
    import zerolag.orgs.models
    import zerolag.outside.models
    import zerolag.proxy.metering
    import zerolag.proxy.tokens
    import zerolag.runtime.models
    import zerolag.sharing.models
    import zerolag.skills.models
    import zerolag.teams.models
    import zerolag.tools.models
    import zerolag.versions.models  # noqa: F401


def make_engine(url: str, *, pool_size: int = 20, max_overflow: int = 20) -> AsyncEngine:
    """Every agent runs inside the API and shares this pool (chat and io agents' runs, task
    steps), so it is wider than SQLAlchemy's 5 + 10."""
    return create_async_engine(
        url, pool_pre_ping=True, pool_size=pool_size, max_overflow=max_overflow
    )


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
