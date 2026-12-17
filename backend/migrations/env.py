
import asyncio
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import pool
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine


# ---------------------------------------------------------
# Project paths and environment configuration
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = PROJECT_ROOT / "backend"

load_dotenv(PROJECT_ROOT / ".env")

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


# ---------------------------------------------------------
# Application imports
# ---------------------------------------------------------

from app.core.settings import get_settings
from app.infrastructure.database.engine import postgresql_connect_args
from app.infrastructure.database.base import Base
from app.infrastructure.database import models  # noqa: F401

# Import model modules here as they are created.
# Example:
# from app.infrastructure.database.models import tenant, user


# ---------------------------------------------------------
# Alembic configuration
# ---------------------------------------------------------

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


# ---------------------------------------------------------
# Database connection configuration
# ---------------------------------------------------------

def get_database_url() -> URL:
    """Build the database URL using application settings."""

    database = get_settings().database

    if not database.password_env:
        raise ValueError(
            "Database password environment variable is not configured."
        )

    password_env = os.getenv("DB_PASSWORD_ENV", database.password_env)
    password = os.getenv(password_env)

    if not password:
        raise RuntimeError(
            f"Required environment variable "
            f"'{password_env}' is missing."
        )

    if not all(
        [
            database.driver,
            database.host,
            database.name,
            database.username,
        ]
    ):
        raise ValueError("Database connection configuration is incomplete.")

    return URL.create(
        drivername=database.driver,
        username=os.getenv("DB_USERNAME", database.username),
        password=password,
        host=os.getenv("DB_HOST", database.host),
        port=int(os.getenv("DB_PORT", str(database.port))),
        database=os.getenv("DB_NAME", database.name),
    )


# ---------------------------------------------------------
# Offline migrations
# ---------------------------------------------------------

def run_migrations_offline() -> None:
    """Generate migration SQL without connecting to PostgreSQL."""

    context.configure(
        url=get_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


# ---------------------------------------------------------
# Online migrations
# ---------------------------------------------------------

def do_run_migrations(connection) -> None:
    """Execute migrations using the supplied connection."""

    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations using the asynchronous SQLAlchemy engine."""

    # Pass the URL object directly.
    # Do not convert it to str(), because that masks its password.
    connectable = create_async_engine(
        get_database_url(),
        poolclass=pool.NullPool,
        connect_args=postgresql_connect_args(
            get_settings().database.ssl_mode or "disable",
            get_settings().database.query_timeout_seconds,
        ),
    )

    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


# ---------------------------------------------------------
# Migration entry point
# ---------------------------------------------------------

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
