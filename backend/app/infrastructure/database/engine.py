
import os
import ssl
from functools import lru_cache

from dotenv import load_dotenv
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config_loader import PROJECT_ROOT
from app.core.settings import get_settings


def postgresql_connect_args(ssl_mode: str | None, query_timeout_seconds: int) -> dict:
    """Build secure asyncpg options shared by runtime and migration engines."""
    if ssl_mode == "disable":
        ssl_option: bool | ssl.SSLContext = False
    elif ssl_mode == "require":
        ssl_option = True
    elif ssl_mode == "verify-full":
        ssl_option = ssl.create_default_context()
    else:
        raise ValueError("Unsupported PostgreSQL SSL mode.")
    return {
        "command_timeout": query_timeout_seconds,
        "server_settings": {"application_name": "database-insight-ai"},
        "ssl": ssl_option,
    }


def create_database_engine() -> AsyncEngine:
    """
    Create an asynchronous SQLAlchemy database engine.

    Database credentials are resolved from environment variables.
    Secrets are never logged or embedded in source code.
    """

    # Load local environment variables.
    load_dotenv(PROJECT_ROOT / ".env")

    settings = get_settings()
    database = settings.database

    if database.platform != "postgresql":
        raise NotImplementedError(
            f"Database platform '{database.platform}' "
            "is not implemented yet."
        )

    if not database.password_env:
        raise ValueError("Database password environment variable is not configured.")

    password_env = os.getenv("DB_PASSWORD_ENV", database.password_env)
    password = os.getenv(password_env)

    if not password:
        raise RuntimeError(
            f"Required environment variable '{password_env}' is missing."
        )

    if not all(
        [database.driver, database.host, database.name, database.username]
    ):
        raise ValueError("Database connection configuration is incomplete.")

    database_url = URL.create(
        drivername=database.driver,
        username=os.getenv("DB_USERNAME", database.username),
        password=password,
        host=os.getenv("DB_HOST", database.host),
        port=int(os.getenv("DB_PORT", str(database.port))),
        database=os.getenv("DB_NAME", database.name),
    )

    connect_args = postgresql_connect_args(
        database.ssl_mode or "disable",
        database.query_timeout_seconds,
    )

    engine = create_async_engine(
        database_url,
        pool_size=database.pool_size,
        max_overflow=database.max_overflow,
        pool_timeout=database.pool_timeout_seconds,
        pool_pre_ping=True,
        connect_args=connect_args,
    )

    return engine


@lru_cache(maxsize=1)
def get_database_engine() -> AsyncEngine:
    """Return the application-wide database engine."""

    return create_database_engine()
