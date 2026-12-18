"""Secure connection and read-query services for tenant data sources."""

import os
import json
import ipaddress
import re
import ssl
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.infrastructure.database.models import DataSource
from app.providers.schema_discovery import SchemaSnapshot, discover_schema_async
from app.security.sql_validation import validate_read_query

DatabaseType = Literal["postgresql", "sqlserver", "mysql", "oracle"]
SSLMode = Literal["disable", "require", "verify-full"]

_DEFAULT_PORTS: dict[str, int] = {
    "postgresql": 5432,
    "sqlserver": 1433,
    "mysql": 3306,
    "oracle": 1521,
}
_DRIVERS: dict[str, str] = {
    "postgresql": "postgresql+asyncpg",
    "sqlserver": "mssql+aioodbc",
    "mysql": "mysql+asyncmy",
    "oracle": "oracle+oracledb",
}
_DIALECTS: dict[str, str] = {
    "postgresql": "postgres",
    "sqlserver": "tsql",
    "mysql": "mysql",
    "oracle": "oracle",
}
_ENGINE_DIALECTS: dict[str, str] = {
    "postgresql": "postgresql",
    "sqlserver": "mssql",
    "mysql": "mysql",
    "oracle": "oracle",
}
_SECRET_ENV_REFERENCE = re.compile(r"^(?:env:)?([A-Za-z_][A-Za-z0-9_]*)$")


class SourceDatabaseSettings(BaseModel):
    """Non-secret database connection settings for a tenant data source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    database_type: DatabaseType
    host: str = Field(min_length=1, max_length=255)
    database_name: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=255)
    password_reference: str = Field(min_length=1, max_length=500)
    port: int | None = Field(default=None, ge=1, le=65535)
    ssl_mode: SSLMode = "require"
    connect_timeout_seconds: int = Field(default=10, ge=1, le=120)
    query_timeout_seconds: int = Field(default=30, ge=1, le=3600)
    pool_size: int = Field(default=2, ge=1, le=20)
    max_overflow: int = Field(default=2, ge=0, le=20)
    read_only_required: bool = True

    @field_validator("host", "database_name", "username", "password_reference")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Connection settings must not be blank.")
        return value

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        host = value.strip().rstrip(".").lower()
        if not host or any(character in host for character in "/\\?#@%") or any(
            character.isspace() for character in host
        ):
            raise ValueError("Database host must be a hostname or IP address.")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if len(host) > 253 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                raise ValueError("Database host must be a hostname or IP address.")
        return host


def validate_source_host_policy(
    host: str,
    port: int | None,
    database_type: DatabaseType,
    environment: str,
    allowed_endpoints: Sequence[str],
) -> None:
    """Require exact host and port destinations outside local development."""

    if environment == "local":
        return
    normalized = host.strip().rstrip(".").lower()
    endpoint = f"{normalized}:{port or _DEFAULT_PORTS[database_type]}"
    approved = {entry.strip().lower() for entry in allowed_endpoints}
    if not approved or endpoint not in approved:
        raise ValueError("Database endpoint is not approved for outbound connections.")


def resolve_password(
    password_reference: str,
    tenant_id: UUID,
    environ: Mapping[str, str] | None = None,
) -> SecretStr:
    """Resolve an environment-backed password reference without logging it.

    Only environment-variable references are supported here. Secret vault
    references require an explicitly configured secret manager integration.
    """

    match = _SECRET_ENV_REFERENCE.fullmatch(password_reference.strip())
    if match is None:
        raise ValueError("Data source password reference must name an environment variable.")
    environment = os.environ if environ is None else environ
    secret_name = match.group(1)
    allowlist_variable = f"DATA_SOURCE_SECRET_ALLOWLIST_TENANT_{tenant_id.hex.upper()}"
    allowed_names = {
        item.strip()
        for item in environment.get(allowlist_variable, "").split(",")
        if item.strip()
    }
    if secret_name not in allowed_names:
        raise ValueError("Data source password reference is not allowlisted.")
    value = environment.get(secret_name)
    if not value:
        raise RuntimeError("Data source password environment variable is missing.")
    return SecretStr(value)


def settings_from_data_source(
    source: DataSource,
    tenant_id: UUID,
) -> SourceDatabaseSettings:
    """Convert an active source into settings after checking its tenant owner."""

    if source.tenant_id != tenant_id:
        raise PermissionError("Data source does not belong to the authenticated tenant.")
    if not source.is_active:
        raise ValueError("Inactive data sources cannot be connected.")
    if not source.secret_reference:
        raise ValueError("Data source has no password reference configured.")
    return SourceDatabaseSettings(
        tenant_id=tenant_id,
        database_type=source.database_type,
        host=source.host,
        port=source.port,
        database_name=source.database_name,
        username=source.username,
        password_reference=source.secret_reference,
        ssl_mode=source.ssl_mode,
        read_only_required=source.read_only_required,
    )


def build_source_url(
    settings: SourceDatabaseSettings,
    password: SecretStr,
) -> URL:
    """Build a SQLAlchemy URL while keeping the password out of string output."""

    if not settings.read_only_required:
        raise ValueError("Data sources must be configured with read-only access.")

    port = settings.port or _DEFAULT_PORTS[settings.database_type]
    query: dict[str, str] = {}

    if settings.database_type == "postgresql":
        return URL.create(
            _DRIVERS[settings.database_type],
            username=settings.username,
            password=password.get_secret_value(),
            host=settings.host,
            port=port,
            database=settings.database_name,
            query=query,
        )

    if settings.database_type == "sqlserver":
        query.update(
            {
                "driver": "ODBC Driver 18 for SQL Server",
                "Encrypt": "no" if settings.ssl_mode == "disable" else "yes",
                "TrustServerCertificate": "no",
                "Connection Timeout": str(settings.connect_timeout_seconds),
            }
        )
        return URL.create(
            _DRIVERS[settings.database_type],
            username=settings.username,
            password=password.get_secret_value(),
            host=settings.host,
            port=port,
            database=settings.database_name,
            query=query,
        )

    if settings.database_type == "mysql":
        return URL.create(
            _DRIVERS[settings.database_type],
            username=settings.username,
            password=password.get_secret_value(),
            host=settings.host,
            port=port,
            database=settings.database_name,
        )

    # Oracle expects a service name. TCPS and server-name verification are
    # enabled by default; python-oracledb runs in its dependency-free Thin mode.
    query.update(
        {
            "service_name": settings.database_name,
            "protocol": "tcp" if settings.ssl_mode == "disable" else "tcps",
        }
    )
    return URL.create(
        _DRIVERS[settings.database_type],
        username=settings.username,
        password=password.get_secret_value(),
        host=settings.host,
        port=port,
        query=query,
    )


def create_source_engine(
    settings: SourceDatabaseSettings,
    environ: Mapping[str, str] | None = None,
) -> AsyncEngine:
    """Create a pooled async engine for one supported source database."""

    password = resolve_password(settings.password_reference, settings.tenant_id, environ)
    url = build_source_url(settings, password)
    connect_args: dict[str, Any] = {"timeout": settings.connect_timeout_seconds}

    if settings.database_type == "postgresql":
        connect_args = {
            "timeout": settings.connect_timeout_seconds,
            "command_timeout": settings.query_timeout_seconds,
        }
        if settings.ssl_mode == "verify-full":
            connect_args["ssl"] = ssl.create_default_context()
        elif settings.ssl_mode == "require":
            connect_args["ssl"] = True
    elif settings.database_type == "mysql":
        connect_args = {
            "connect_timeout": settings.connect_timeout_seconds,
            "read_timeout": settings.query_timeout_seconds,
        }
        if settings.ssl_mode != "disable":
            connect_args["ssl"] = ssl.create_default_context()
    elif settings.database_type == "sqlserver":
        connect_args = {"timeout": settings.connect_timeout_seconds}
    elif settings.database_type == "oracle":
        connect_args = {
            "tcp_connect_timeout": settings.connect_timeout_seconds,
            "ssl_server_dn_match": settings.ssl_mode != "disable",
        }

    return create_async_engine(
        url,
        connect_args=connect_args,
        pool_size=settings.pool_size,
        max_overflow=settings.max_overflow,
        pool_pre_ping=True,
        pool_timeout=settings.connect_timeout_seconds,
    )


async def execute_read_query(
    engine: AsyncEngine,
    database_type: DatabaseType,
    sql: str,
    max_rows: int,
    allowed_relations: Sequence[tuple[str, str | None]],
    max_result_bytes: int | None = None,
    max_sql_ast_nodes: int = 400,
    max_sql_joins: int = 4,
    max_sql_subqueries: int = 3,
) -> dict[str, Any]:
    """Validate, execute read-only, and cap rows and serialized result size."""

    if max_result_bytes is not None and max_result_bytes < 1:
        raise ValueError("max_result_bytes must be positive.")

    validated = validate_read_query(
        sql,
        _DIALECTS[database_type],
        max_rows + 1,
        allowed_relations,
        max_ast_nodes=max_sql_ast_nodes,
        max_joins=max_sql_joins,
        max_subqueries=max_sql_subqueries,
    )
    if engine.dialect.name != _ENGINE_DIALECTS[database_type]:
        raise ValueError("Query dialect does not match the connected data source.")

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            if database_type in {"postgresql", "mysql", "oracle"}:
                await connection.execute(text("SET TRANSACTION READ ONLY"))
            result = await connection.execute(text(validated.sql))
            columns = list(result.keys())
            rows: list[dict[str, Any]] = []
            truncated = False
            result_rows = result.mappings()
            remaining_bytes = None
            if max_result_bytes is not None:
                column_bytes = len(_json_bytes(columns))
                # Reserve space for the rest of the response envelope and JSON
                # punctuation so the complete payload stays below its limit.
                remaining_bytes = max_result_bytes - column_bytes - 256
                if remaining_bytes < 0:
                    return {
                        "columns": [],
                        "rows": [],
                        "row_count": 0,
                        "truncated": True,
                    }

            while len(rows) <= max_rows:
                batch = result_rows.fetchmany(1)
                if not batch:
                    break
                if len(rows) == max_rows:
                    truncated = True
                    break
                row = {
                    key: _json_safe_value(value) for key, value in dict(batch[0]).items()
                }
                row_bytes = len(_json_bytes(row)) + 1
                if remaining_bytes is not None and row_bytes > remaining_bytes:
                    truncated = True
                    break
                rows.append(row)
                if remaining_bytes is not None:
                    remaining_bytes -= row_bytes
            return {
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "truncated": truncated,
            }
        finally:
            await transaction.rollback()


def _json_safe_value(value: Any) -> Any:
    """Replace binary values (images, hashes, rowversions) with a short label.

    Raw bytes cannot be encoded as JSON and are not readable in a result table,
    so return only their size, never their contents.
    """

    if isinstance(value, (bytes, bytearray, memoryview)):
        size = value.nbytes if isinstance(value, memoryview) else len(value)
        return f"[binary data, {size:,} bytes]"
    return value


def _json_bytes(value: Any) -> bytes:
    """Measure JSON-compatible query values without leaking their contents."""

    return json.dumps(
        value,
        default=str,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


async def discover_source_schema(
    engine: AsyncEngine,
    database_type: DatabaseType,
    schemas: tuple[str, ...] | None = None,
) -> SchemaSnapshot:
    """Inspect metadata in a read-only transaction on a configured source."""

    if engine.dialect.name != _ENGINE_DIALECTS[database_type]:
        raise ValueError("Schema dialect does not match the connected data source.")

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            if database_type in {"postgresql", "mysql", "oracle"}:
                await connection.execute(text("SET TRANSACTION READ ONLY"))
            return await discover_schema_async(connection, schemas)
        finally:
            await transaction.rollback()
