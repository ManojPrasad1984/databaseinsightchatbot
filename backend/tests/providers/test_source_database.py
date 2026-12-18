import asyncio
import inspect
import json
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import asyncmy
import pytest
from pydantic import SecretStr, ValidationError
from app.providers.source_database import (
    SourceDatabaseSettings,
    build_source_url,
    create_source_engine,
    discover_source_schema,
    execute_read_query,
    resolve_password,
    settings_from_data_source,
    validate_source_host_policy,
)
from app.infrastructure.database.models import DataSource
from app.security.sql_validation import SQLValidationError
from app.providers.schema_discovery import SchemaSnapshot


@pytest.mark.parametrize("host", ["http://127.0.0.1", "db.example.test/path", "bad host"])
def test_source_host_rejects_url_syntax_and_whitespace(host):
    with pytest.raises(ValidationError, match="hostname or IP address"):
        SourceDatabaseSettings(
            tenant_id=uuid4(),
            database_type="postgresql",
            host=host,
            database_name="analytics",
            username="reader",
            password_reference="SOURCE_DB_PASSWORD",
        )


def test_nonlocal_source_host_policy_requires_exact_allowlist_match():
    validate_source_host_policy("DB.INTERNAL.", 5432, "postgresql", "production", ["db.internal:5432"])
    validate_source_host_policy("arbitrary.internal", None, "postgresql", "local", [])

    with pytest.raises(ValueError, match="not approved"):
        validate_source_host_policy("other.internal", 5432, "postgresql", "production", ["db.internal:5432"])
    with pytest.raises(ValueError, match="not approved"):
        validate_source_host_policy("db.internal", 9000, "postgresql", "demo", ["db.internal:5432"])


@pytest.mark.parametrize(
    ("database_type", "driver", "port"),
    [
        ("postgresql", "postgresql+asyncpg", 5432),
        ("sqlserver", "mssql+aioodbc", 1433),
        ("mysql", "mysql+asyncmy", 3306),
        ("oracle", "oracle+oracledb", 1521),
    ],
)
def test_source_engines_support_all_configured_dialects(database_type, driver, port):
    tenant_id = uuid4()
    settings = SourceDatabaseSettings(
        tenant_id=tenant_id,
        database_type=database_type,
        host="db.example.test",
        database_name="analytics",
        username="reader",
        password_reference="env:SOURCE_DB_PASSWORD",
    )

    engine = create_source_engine(settings, {
        f"DATA_SOURCE_SECRET_ALLOWLIST_TENANT_{tenant_id.hex.upper()}": "SOURCE_DB_PASSWORD",
        "SOURCE_DB_PASSWORD": "do-not-log-this",
    })
    try:
        assert engine.url.drivername == driver
        assert engine.url.port == port
        assert engine.url.password == "do-not-log-this"
        assert "do-not-log-this" not in engine.url.render_as_string(hide_password=True)
        assert "do-not-log-this" not in repr(engine)
        if database_type == "oracle":
            assert engine.url.query["service_name"] == "analytics"
            assert engine.url.query["protocol"] == "tcps"
        if database_type == "sqlserver":
            assert engine.url.query["driver"] == "ODBC Driver 18 for SQL Server"
            assert engine.url.query["TrustServerCertificate"] == "no"
    finally:
        asyncio.run(engine.dispose())


def test_mysql_connection_options_match_asyncmy_driver_signature():
    tenant_id = uuid4()
    settings = SourceDatabaseSettings(
        tenant_id=tenant_id,
        database_type="mysql",
        host="db.example.test",
        database_name="analytics",
        username="reader",
        password_reference="SOURCE_DB_PASSWORD",
    )
    environment = {
        f"DATA_SOURCE_SECRET_ALLOWLIST_TENANT_{tenant_id.hex.upper()}": "SOURCE_DB_PASSWORD",
        "SOURCE_DB_PASSWORD": "local-test-value",
    }

    with patch("app.providers.source_database.create_async_engine") as create_engine:
        create_source_engine(settings, environment)

    connect_args = create_engine.call_args.kwargs["connect_args"]
    supported_options = inspect.signature(asyncmy.connect).parameters
    assert set(connect_args) <= set(supported_options)
    assert "read_timeout" in connect_args


def test_password_reference_requires_an_environment_variable():
    tenant_id = uuid4()
    allowlist = f"DATA_SOURCE_SECRET_ALLOWLIST_TENANT_{tenant_id.hex.upper()}"
    with pytest.raises(RuntimeError, match="environment variable is missing"):
        resolve_password("SOURCE_DB_PASSWORD", tenant_id, {
            allowlist: "SOURCE_DB_PASSWORD",
        })

    with pytest.raises(ValueError, match="not allowlisted"):
        resolve_password("POSTGRES_PASSWORD", tenant_id, {
            allowlist: "SOURCE_DB_PASSWORD",
            "POSTGRES_PASSWORD": "platform-secret",
        })

    other_tenant = uuid4()
    with pytest.raises(ValueError, match="not allowlisted"):
        resolve_password("SOURCE_DB_PASSWORD", other_tenant, {
            allowlist: "SOURCE_DB_PASSWORD",
            "SOURCE_DB_PASSWORD": "tenant-secret",
        })

    with pytest.raises(ValueError, match="environment variable"):
        resolve_password("vault://database/password", tenant_id, {})


def test_source_database_cannot_disable_read_only_access():
    settings = SourceDatabaseSettings(
        tenant_id=uuid4(),
        database_type="postgresql",
        host="localhost",
        database_name="analytics",
        username="reader",
        password_reference="SOURCE_DB_PASSWORD",
        read_only_required=False,
    )

    with pytest.raises(ValueError, match="read-only"):
        build_source_url(settings, SecretStr("password"))


def test_tenant_data_source_record_maps_to_provider_settings():
    tenant_id = uuid4()
    source = DataSource(
        id=uuid4(),
        tenant_id=tenant_id,
        name="warehouse",
        database_type="postgresql",
        host="localhost",
        port=5432,
        database_name="warehouse",
        username="reader",
        secret_reference="env:WAREHOUSE_PASSWORD",
        ssl_mode="require",
        read_only_required=True,
        is_active=True,
    )

    settings = settings_from_data_source(source, tenant_id)

    assert settings.database_type == "postgresql"
    assert settings.password_reference == "env:WAREHOUSE_PASSWORD"
    assert settings.read_only_required


def test_data_source_from_another_tenant_is_rejected():
    source = DataSource(
        id=uuid4(),
        tenant_id=uuid4(),
        name="other-tenant-warehouse",
        database_type="postgresql",
        host="localhost",
        database_name="warehouse",
        username="reader",
        secret_reference="env:WAREHOUSE_PASSWORD",
        ssl_mode="require",
        read_only_required=True,
    )

    with pytest.raises(PermissionError, match="authenticated tenant"):
        settings_from_data_source(source, uuid4())


def test_invalid_database_type_is_rejected():
    with pytest.raises(ValidationError):
        SourceDatabaseSettings(
            tenant_id=uuid4(),
            database_type="sqlite",
            host="localhost",
            database_name="analytics",
            username="reader",
            password_reference="PASSWORD",
        )


def test_read_query_execution_is_bounded_and_read_only_validated():
    async def run():
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        connection = AsyncMock()
        connection.dialect.name = "postgresql"
        transaction = AsyncMock()
        connection.begin.return_value = transaction
        connection_context = MagicMock()
        connection_context.__aenter__ = AsyncMock(return_value=connection)
        connection_context.__aexit__ = AsyncMock(return_value=None)
        engine.connect.return_value = connection_context

        result = MagicMock()
        result.keys.return_value = ["value"]
        result.mappings.return_value.fetchmany.side_effect = [
            [{"value": 1}],
            [{"value": 2}],
            [{"value": 3}],
        ]
        connection.execute.side_effect = [MagicMock(), result]

        rows = await execute_read_query(
            engine,
            "postgresql",
            "SELECT value FROM numbers ORDER BY value",
            max_rows=2,
            allowed_relations=(("numbers", None),),
        )

        assert rows == {
            "columns": ["value"],
            "rows": [{"value": 1}, {"value": 2}],
            "row_count": 2,
            "truncated": True,
        }
        assert connection.execute.await_count == 2
        assert "SET TRANSACTION READ ONLY" in connection.execute.await_args_list[0].args[0].text
        assert "LIMIT 3" in connection.execute.await_args_list[1].args[0].text.upper()
        assert result.mappings.return_value.fetchmany.call_count == 3
        result.mappings.return_value.fetchmany.assert_called_with(1)
        transaction.rollback.assert_awaited_once()

        with pytest.raises(SQLValidationError):
            await execute_read_query(
                engine,
                "postgresql",
                "DELETE FROM numbers",
                max_rows=2,
                allowed_relations=(("numbers", None),),
            )

    asyncio.run(run())


def test_read_query_stops_at_serialized_result_size_limit():
    async def run():
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        connection = AsyncMock()
        transaction = AsyncMock()
        connection.begin.return_value = transaction
        connection_context = MagicMock()
        connection_context.__aenter__ = AsyncMock(return_value=connection)
        connection_context.__aexit__ = AsyncMock(return_value=None)
        engine.connect.return_value = connection_context

        result = MagicMock()
        result.keys.return_value = ["value"]
        result.mappings.return_value.fetchmany.side_effect = [
            [{"value": "small"}],
            [{"value": "this value is larger than the remaining output budget"}],
        ]
        connection.execute.side_effect = [MagicMock(), result]
        columns_size = len(json.dumps(["value"], separators=(",", ":")).encode())
        row_size = len(json.dumps({"value": "small"}, separators=(",", ":")).encode()) + 1

        rows = await execute_read_query(
            engine,
            "postgresql",
            "SELECT value FROM numbers",
            max_rows=10,
            allowed_relations=(("numbers", None),),
            max_result_bytes=columns_size + 256 + row_size,
        )

        assert rows == {
            "columns": ["value"],
            "rows": [{"value": "small"}],
            "row_count": 1,
            "truncated": True,
        }
        assert result.mappings.return_value.fetchmany.call_count == 2
        transaction.rollback.assert_awaited_once()

    asyncio.run(run())


def test_query_engine_must_match_requested_dialect():
    async def run():
        engine = MagicMock()
        engine.dialect.name = "mysql"

        with pytest.raises(ValueError, match="does not match"):
            await execute_read_query(
                engine,
                "postgresql",
                "SELECT 1",
                max_rows=10,
                allowed_relations=(),
            )

    asyncio.run(run())


def test_schema_discovery_runs_inside_a_read_only_transaction():
    async def run():
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        connection = AsyncMock()
        connection.dialect.name = "postgresql"
        transaction = AsyncMock()
        connection.begin.return_value = transaction
        snapshot = SchemaSnapshot("postgresql", ("public",), ())
        connection.run_sync.return_value = snapshot
        connection_context = MagicMock()
        connection_context.__aenter__ = AsyncMock(return_value=connection)
        connection_context.__aexit__ = AsyncMock(return_value=None)
        engine.connect.return_value = connection_context

        discovered = await discover_source_schema(engine, "postgresql")

        assert discovered == snapshot
        assert "SET TRANSACTION READ ONLY" in connection.execute.await_args.args[0].text
        connection.run_sync.assert_awaited_once()
        transaction.rollback.assert_awaited_once()

    asyncio.run(run())


def test_binary_result_values_are_replaced_with_a_json_safe_label():
    async def run():
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        connection = AsyncMock()
        connection.dialect.name = "postgresql"
        connection.begin.return_value = AsyncMock()
        connection_context = MagicMock()
        connection_context.__aenter__ = AsyncMock(return_value=connection)
        connection_context.__aexit__ = AsyncMock(return_value=None)
        engine.connect.return_value = connection_context

        result = MagicMock()
        result.keys.return_value = ["name", "photo", "stamp"]
        result.mappings.return_value.fetchmany.side_effect = [
            [{"name": "Bike", "photo": b"\x89PNG\x00\xff" * 500, "stamp": memoryview(b"\x00" * 8)}],
            [],
        ]
        connection.execute.side_effect = [MagicMock(), result]

        rows = await execute_read_query(
            engine,
            "postgresql",
            "SELECT name, photo, stamp FROM products",
            max_rows=5,
            allowed_relations=(("products", None),),
        )

        assert rows["rows"] == [
            {"name": "Bike", "photo": "[binary data, 3,000 bytes]", "stamp": "[binary data, 8 bytes]"}
        ]
        json.dumps(rows)

    asyncio.run(run())
