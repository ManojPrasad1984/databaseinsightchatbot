
import asyncio

from sqlalchemy import text

from app.infrastructure.database.engine import get_database_engine


async def verify_database_connection():
    engine = get_database_engine()

    try:
        async with engine.connect() as connection:
            result = await connection.execute(text("SELECT 1"))
            value = result.scalar_one()

            print("Database connection: SUCCESS")
            print("Test query result:", value)

    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(verify_database_connection())
