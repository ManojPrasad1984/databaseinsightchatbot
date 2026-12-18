
from collections.abc import AsyncGenerator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, with_loader_criteria

from app.infrastructure.database.engine import get_database_engine
from app.infrastructure.database.models import (
    AuditLog,
    Conversation,
    DataSource,
    DataSourceSchemaSnapshot,
    Message,
    QueryHistory,
    TenantAITokenUsage,
    TenantQueryRateWindow,
    Tenant,
    User,
)

_TENANT_SCOPED_MODELS = (
    AuditLog,
    Conversation,
    DataSource,
    DataSourceSchemaSnapshot,
    Message,
    QueryHistory,
    TenantAITokenUsage,
    TenantQueryRateWindow,
    User,
)


@event.listens_for(Session, "do_orm_execute")
def _apply_tenant_read_filter(execute_state) -> None:
    """Add a tenant predicate to every ORM SELECT in an authenticated session."""

    tenant_id = execute_state.session.info.get("tenant_id")
    if tenant_id is None:
        if execute_state.is_update or execute_state.is_delete:
            raise PermissionError("Tenant context is required for bulk ORM writes.")
        return
    if not (execute_state.is_select or execute_state.is_update or execute_state.is_delete):
        return

    statement = execute_state.statement.options(
        with_loader_criteria(
            Tenant,
            lambda tenant: tenant.id == tenant_id,
            include_aliases=True,
        )
    )
    for model in _TENANT_SCOPED_MODELS:
        statement = statement.options(
            with_loader_criteria(
                model,
                lambda row: row.tenant_id == tenant_id,
                include_aliases=True,
            )
        )
    execute_state.statement = statement


@event.listens_for(Session, "before_flush")
def _enforce_tenant_write_scope(session, _flush_context, _instances) -> None:
    """Reject tenant-owned writes without an authenticated matching context."""

    tenant_id = session.info.get("tenant_id")
    changed = session.new.union(session.dirty).union(session.deleted)
    for instance in changed:
        if isinstance(instance, Tenant):
            if tenant_id is not None:
                raise PermissionError("Tenant records cannot be changed from a tenant session.")
            continue
        if isinstance(instance, _TENANT_SCOPED_MODELS):
            if tenant_id is None:
                raise PermissionError("Tenant context is required for tenant-owned writes.")
            if instance.tenant_id != tenant_id:
                raise PermissionError("Write is outside the authenticated tenant.")


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """
    Create an asynchronous SQLAlchemy session factory.
    """

    return async_sessionmaker(
        bind=get_database_engine(),
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )


async def get_database_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Provide a database session and ensure it is closed afterward.
    """

    session_factory = get_session_factory()

    async with session_factory() as session:
        yield session
