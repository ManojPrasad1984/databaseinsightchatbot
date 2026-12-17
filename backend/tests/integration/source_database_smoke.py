"""Opt-in, read-only smoke checks for configured source database endpoints.

Run with ``uv run pytest backend/tests/integration/source_database_smoke.py``.
The regular unit suite does not collect this file.
"""

import asyncio
import os
from uuid import NAMESPACE_DNS, uuid5

import pytest

from app.providers.source_database import (
    DatabaseType,
    SourceDatabaseSettings,
    create_source_engine,
    discover_source_schema,
    execute_read_query,
)

_DATABASE_TYPES: tuple[DatabaseType, ...] = (
    "postgresql",
    "sqlserver",
    "mysql",
    "oracle",
)
_DIALECTS = {
    "postgresql": "postgresql",
    "sqlserver": "mssql",
    "mysql": "mysql",
    "oracle": "oracle",
}
_TEST_TENANT_ID = uuid5(NAMESPACE_DNS, "database-insight-ai.provider-smoke")


@pytest.mark.parametrize("database_type", _DATABASE_TYPES)
def test_live_source_database_is_readable_and_discoverable(database_type: DatabaseType):
    """Ping and inspect metadata without selecting business rows or writing."""

    prefix = f"DATABASE_INSIGHT_INTEGRATION_{database_type.upper()}_"
    host = os.getenv(f"{prefix}HOST")
    database_name = os.getenv(f"{prefix}NAME")
    username = os.getenv(f"{prefix}USERNAME")
    password_env = os.getenv(f"{prefix}PASSWORD_ENV")
    supplied = (host, database_name, username, password_env)
    if not any(supplied):
        pytest.skip(f"No {database_type} integration endpoint is configured.")
    if not all(supplied):
        pytest.fail(f"{database_type} integration settings are incomplete.")
    if not os.getenv(password_env):
        pytest.fail(f"{database_type} integration password environment variable is unavailable.")

    allowlist_name = (
        f"DATA_SOURCE_SECRET_ALLOWLIST_TENANT_{_TEST_TENANT_ID.hex.upper()}"
    )
    test_environment = os.environ.copy()
    test_environment[allowlist_name] = password_env
    settings = SourceDatabaseSettings(
        tenant_id=_TEST_TENANT_ID,
        database_type=database_type,
        host=host,
        database_name=database_name,
        username=username,
        password_reference=f"env:{password_env}",
        port=_optional_port(prefix),
        ssl_mode=os.getenv(f"{prefix}SSL_MODE", "require"),
        connect_timeout_seconds=10,
        query_timeout_seconds=30,
        pool_size=1,
        max_overflow=0,
        read_only_required=True,
    )
    engine = create_source_engine(settings, test_environment)

    async def verify():
        stage = "database connection"
        try:
            result = await execute_read_query(
                engine,
                database_type,
                "SELECT 1",
                max_rows=1,
                allowed_relations=(),
            )
            assert result["row_count"] == 1
            stage = "schema discovery"
            snapshot = await discover_source_schema(engine, database_type)
            assert snapshot.dialect == _DIALECTS[database_type]
        except Exception as exc:
            # Connector exceptions can include server details. Keep test output
            # free of credentials and provider response text.
            raise AssertionError(
                f"{database_type} integration check failed during {stage} "
                f"({type(exc).__name__}); inspect the provider configuration privately."
            ) from None
        finally:
            await engine.dispose()

    asyncio.run(verify())


def _optional_port(prefix: str) -> int | None:
    value = os.getenv(f"{prefix}PORT")
    if value is None or not value.strip():
        return None
    try:
        return int(value)
    except ValueError:
        pytest.fail("Database integration port must be an integer.")
