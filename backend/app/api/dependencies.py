
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import get_database_session


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Provide an asynchronous database session to API endpoints.
    """

    async for session in get_database_session():
        yield session
