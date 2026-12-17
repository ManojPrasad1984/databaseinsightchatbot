import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.infrastructure.database.tenant_rate_limit import acquire_tenant_query_slot


def test_tenant_rate_slot_uses_atomic_postgresql_upsert():
    async def run():
        tenant_id = uuid4()
        session = MagicMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = tenant_id
        session.execute = AsyncMock(return_value=result)
        session.commit = AsyncMock()

        acquired = await acquire_tenant_query_slot(session, tenant_id, 30)

        assert acquired is True
        statement = session.execute.await_args.args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT (tenant_id) DO UPDATE" in sql
        assert "date_trunc" in sql
        assert "request_count" in sql
        assert "RETURNING tenant_query_rate_windows.tenant_id" in sql
        session.commit.assert_awaited_once()

    asyncio.run(run())


def test_tenant_rate_slot_denies_when_window_limit_is_reached():
    async def run():
        session = MagicMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(return_value=result)
        session.commit = AsyncMock()

        assert await acquire_tenant_query_slot(session, uuid4(), 1) is False

    asyncio.run(run())


def test_tenant_rate_limit_must_be_positive():
    with pytest.raises(ValueError, match="must be positive"):
        asyncio.run(acquire_tenant_query_slot(MagicMock(), uuid4(), 0))
