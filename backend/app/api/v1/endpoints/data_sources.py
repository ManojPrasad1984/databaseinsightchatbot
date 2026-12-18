"""Tenant-scoped data source listing and schema discovery endpoints."""

from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.authentication import get_current_user, require_tenant_admin
from app.api.dependencies import get_db_session
from app.core.settings import get_settings
from app.infrastructure.database.models import AuditLog, DataSource, User
from app.providers.source_database import (
    DatabaseType,
    SSLMode,
    SourceDatabaseSettings,
    create_source_engine,
    discover_source_schema,
    resolve_password,
    settings_from_data_source,
    validate_source_host_policy,
)
from app.services.schema_catalog import (
    get_latest_schema_snapshot,
    persist_schema_snapshot,
    schema_fingerprint,
)

router = APIRouter(prefix="/data-sources", tags=["Data Sources"])


class DataSourceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str
    database_type: str
    is_active: bool


class DataSourceList(BaseModel):
    items: list[DataSourceSummary]
    can_manage: bool = False


class DataSourceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    database_type: DatabaseType
    host: str = Field(min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database_name: str = Field(min_length=1, max_length=255)
    username: str = Field(min_length=1, max_length=255)
    password_reference: str = Field(
        min_length=1,
        max_length=500,
        pattern=r"^(?:env:)?[A-Za-z_][A-Za-z0-9_]*$",
    )
    ssl_mode: SSLMode = "require"

    @field_validator("name", "host", "database_name", "username")
    @classmethod
    def trim_and_require_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This value must not be blank.")
        return normalized


class DataSourceCreateResponse(DataSourceSummary):
    schema_snapshot_id: UUID
    schema_hash: str


class DataSourceStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool


class DataSourceStatusResponse(DataSourceSummary):
    pass


class SchemaDiscoveryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    data_source_id: UUID
    snapshot_id: UUID
    schema_hash: str
    schema_metadata: dict = Field(alias="schema")


@router.get("", response_model=DataSourceList)
async def list_data_sources(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DataSourceList:
    statement = select(DataSource).where(DataSource.tenant_id == user.tenant_id)
    if not user.is_tenant_admin:
        statement = statement.where(DataSource.is_active.is_(True))
    sources = await session.scalars(statement.order_by(DataSource.name))
    return DataSourceList(
        items=[
            DataSourceSummary(
                id=source.id,
                name=source.name,
                database_type=source.database_type,
                is_active=source.is_active,
            )
            for source in sources
        ],
        can_manage=bool(user.is_tenant_admin),
    )


@router.post("", response_model=DataSourceCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_data_source(
    request: DataSourceCreateRequest,
    user: User = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_db_session),
) -> DataSourceCreateResponse:
    """Validate a read-only source, discover its schema, and register it."""

    if request.ssl_mode == "disable" and get_settings().environment != "local":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unencrypted database connections are allowed only in local development.",
        )

    try:
        app_settings = get_settings()
        settings = SourceDatabaseSettings(
            tenant_id=user.tenant_id,
            database_type=request.database_type,
            host=request.host,
            port=request.port,
            database_name=request.database_name,
            username=request.username,
            password_reference=request.password_reference,
            ssl_mode=request.ssl_mode,
            read_only_required=True,
        )
        validate_source_host_policy(
            settings.host,
            settings.port,
            settings.database_type,
            app_settings.environment,
            app_settings.security.allowed_source_endpoints,
        )
        # Fail clearly when the secret name is not configured; never receive or
        # persist a plaintext database password through this API.
        resolve_password(settings.password_reference, user.tenant_id)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Check the source settings, approved host, and tenant password allowlist.",
        ) from exc

    source = DataSource(
        tenant_id=user.tenant_id,
        name=request.name.strip(),
        database_type=request.database_type,
        host=request.host.strip(),
        port=request.port,
        database_name=request.database_name.strip(),
        username=request.username.strip(),
        secret_reference=request.password_reference.strip(),
        ssl_mode=request.ssl_mode,
        is_active=True,
        read_only_required=True,
    )
    engine = None
    try:
        engine = create_source_engine(settings)
        snapshot = await discover_source_schema(engine, settings.database_type)
        session.add(source)
        await session.flush()
        snapshot_id = await persist_schema_snapshot(
            session,
            user.tenant_id,
            source.id,
            snapshot,
        )
        session.add(AuditLog(
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            event_type="data_source.created",
            resource_type="data_source",
            resource_id=source.id,
            details={"database_type": source.database_type, "ssl_mode": source.ssl_mode},
        ))
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A data source with this name already exists for this tenant.",
        ) from exc
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The data source could not be validated. Check its host, TLS, and read-only credentials.",
        ) from exc
    finally:
        if engine is not None:
            try:
                await engine.dispose()
            except Exception:
                pass

    return DataSourceCreateResponse(
        id=source.id,
        name=source.name,
        database_type=source.database_type,
        is_active=source.is_active,
        schema_snapshot_id=snapshot_id,
        schema_hash=schema_fingerprint(snapshot),
    )


@router.patch("/{data_source_id}", response_model=DataSourceStatusResponse)
async def set_data_source_status(
    data_source_id: UUID,
    request: DataSourceStatusRequest,
    user: User = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_db_session),
) -> DataSourceStatusResponse:
    """Soft-enable or disable a tenant-owned source and record an audit event."""
    result = await session.execute(
        select(DataSource).where(
            DataSource.id == data_source_id,
            DataSource.tenant_id == user.tenant_id,
        )
    )
    source = result.scalar_one_or_none()
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Data source was not found.")
    if source.is_active != request.is_active:
        source.is_active = request.is_active
        session.add(AuditLog(
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            event_type="data_source.activated" if request.is_active else "data_source.deactivated",
            resource_type="data_source",
            resource_id=source.id,
            details={"database_type": source.database_type},
        ))
        await session.commit()
    return DataSourceStatusResponse(
        id=source.id,
        name=source.name,
        database_type=source.database_type,
        is_active=source.is_active,
    )


@router.get("/{data_source_id}/schema", response_model=SchemaDiscoveryResponse)
async def discover_data_source_schema(
    data_source_id: UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SchemaDiscoveryResponse:
    source_result = await session.execute(
        select(DataSource).where(
            DataSource.id == data_source_id,
            DataSource.tenant_id == user.tenant_id,
            DataSource.is_active.is_(True),
        )
    )
    source = source_result.scalar_one_or_none()
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Data source was not found.",
        )

    # Schema discovery is performed when the source is registered or explicitly
    # refreshed. Serve the saved, tenant-scoped version on ordinary page loads
    # instead of connecting to SQL Server and walking the full catalog again.
    stored = await get_latest_schema_snapshot(session, user.tenant_id, source.id)
    if stored is not None:
        return SchemaDiscoveryResponse(
            data_source_id=source.id,
            snapshot_id=stored.id,
            schema_hash=stored.schema_hash,
            schema_metadata=stored.schema_json,
        )

    engine = None
    try:
        settings = settings_from_data_source(source, user.tenant_id)
        app_settings = get_settings()
        validate_source_host_policy(
            settings.host,
            settings.port,
            settings.database_type,
            app_settings.environment,
            app_settings.security.allowed_source_endpoints,
        )
        engine = create_source_engine(settings)
        snapshot = await discover_source_schema(engine, settings.database_type)
        snapshot_id = await persist_schema_snapshot(
            session,
            user.tenant_id,
            source.id,
            snapshot,
        )
        session.add(AuditLog(
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            event_type="data_source.schema_refreshed",
            resource_type="data_source",
            resource_id=source.id,
            details={"schema_hash": schema_fingerprint(snapshot)},
        ))
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Schema discovery is unavailable for this data source.",
        ) from exc
    finally:
        if engine is not None:
            try:
                await engine.dispose()
            except Exception:
                pass

    return SchemaDiscoveryResponse(
        data_source_id=source.id,
        snapshot_id=snapshot_id,
        schema_hash=schema_fingerprint(snapshot),
        schema_metadata=snapshot.to_dict(),
    )


@router.post("/{data_source_id}/schema/refresh", response_model=SchemaDiscoveryResponse)
async def refresh_data_source_schema(
    data_source_id: UUID,
    user: User = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_db_session),
) -> SchemaDiscoveryResponse:
    """Explicitly re-discover metadata and save a new versioned snapshot."""
    source_result = await session.execute(
        select(DataSource).where(
            DataSource.id == data_source_id,
            DataSource.tenant_id == user.tenant_id,
            DataSource.is_active.is_(True),
        )
    )
    source = source_result.scalar_one_or_none()
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Data source was not found.",
        )

    engine = None
    try:
        settings = settings_from_data_source(source, user.tenant_id)
        app_settings = get_settings()
        validate_source_host_policy(
            settings.host,
            settings.port,
            settings.database_type,
            app_settings.environment,
            app_settings.security.allowed_source_endpoints,
        )
        engine = create_source_engine(settings)
        snapshot = await discover_source_schema(engine, settings.database_type)
        snapshot_id = await persist_schema_snapshot(
            session,
            user.tenant_id,
            source.id,
            snapshot,
        )
        schema_hash = schema_fingerprint(snapshot)
        session.add(AuditLog(
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            event_type="data_source.schema_refreshed",
            resource_type="data_source",
            resource_id=source.id,
            details={"schema_hash": schema_hash, "relation_count": len(snapshot.relations)},
        ))
        await session.commit()
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Schema refresh is unavailable for this data source. Check its connection and read-only permissions.",
        ) from exc
    finally:
        if engine is not None:
            try:
                await engine.dispose()
            except Exception:
                pass

    return SchemaDiscoveryResponse(
        data_source_id=source.id,
        snapshot_id=snapshot_id,
        schema_hash=schema_hash,
        schema_metadata=snapshot.to_dict(),
    )
