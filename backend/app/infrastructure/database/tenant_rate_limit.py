"""Cross-replica per-tenant query rate admission backed by PostgreSQL."""

from uuid import UUID

from sqlalchemy import and_, case, func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import TenantQueryRateWindow


async def acquire_tenant_query_slot(
    session: AsyncSession,
    tenant_id: UUID,
    max_requests_per_minute: int,
) -> bool:
    """Atomically admit a request into the current UTC minute for its tenant."""
    if max_requests_per_minute < 1:
        raise ValueError("max_requests_per_minute must be positive.")

    table = TenantQueryRateWindow.__table__
    new_window = func.date_trunc("minute", func.now())
    statement = insert(TenantQueryRateWindow).values(
        tenant_id=tenant_id,
        window_start=new_window,
        request_count=1,
    )
    excluded = statement.excluded
    rollover = excluded.window_start > table.c.window_start
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.tenant_id],
        set_={
            "window_start": case(
                (rollover, excluded.window_start),
                else_=table.c.window_start,
            ),
            "request_count": case(
                (rollover, 1),
                else_=table.c.request_count + 1,
            ),
        },
        where=or_(
            rollover,
            and_(
                excluded.window_start == table.c.window_start,
                table.c.request_count < max_requests_per_minute,
            ),
        ),
    ).returning(table.c.tenant_id)

    result = await session.execute(statement)
    admitted = result.scalar_one_or_none() is not None
    # Keep this short transaction separate so the tenant counter's row lock
    # does not serialize that tenant's entire model and source-query workload.
    await session.commit()
    return admitted
