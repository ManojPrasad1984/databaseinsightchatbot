import asyncio
from datetime import date
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.infrastructure.database.tenant_ai_budget import (
    TenantAITokenBudget,
    TenantAITokenBudgetExceeded,
    TokenReservation,
)


class SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return None


def test_ai_budget_reserves_atomically_for_tenant_and_utc_day():
    async def run():
        tenant_id = uuid4()
        session = MagicMock(info={})
        result = MagicMock()
        result.scalar_one_or_none.return_value = date(2026, 12, 18)
        session.execute = AsyncMock(side_effect=[MagicMock(), result])
        session.commit = AsyncMock()
        factory = MagicMock(return_value=SessionContext(session))
        budget = TenantAITokenBudget(tenant_id, 1000, factory)

        reservation = await budget.reserve([{"role": "user", "content": "count rows"}], 50)

        assert reservation.usage_date == date(2026, 12, 18)
        assert reservation.tokens == len(b"count rows") + 32 + 50
        statement = session.execute.await_args_list[1].args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT (tenant_id, usage_date) DO UPDATE" in sql
        assert "used_tokens" in sql and "reserved_tokens" in sql
        assert "timezone" in sql
        session.commit.assert_awaited_once()
        assert session.info["tenant_id"] == tenant_id

    asyncio.run(run())


def test_ai_budget_denies_a_reservation_when_the_atomic_counter_has_no_capacity():
    async def run():
        tenant_id = uuid4()
        session = MagicMock(info={})
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(side_effect=[MagicMock(), result])
        session.commit = AsyncMock()
        budget = TenantAITokenBudget(tenant_id, 80, MagicMock(return_value=SessionContext(session)))

        with pytest.raises(TenantAITokenBudgetExceeded):
            await budget.reserve([{"role": "user", "content": "count rows"}], 10)
        session.commit.assert_awaited_once()

    asyncio.run(run())


def test_ai_budget_rejects_a_single_call_larger_than_its_daily_allowance():
    session_factory = MagicMock()
    budget = TenantAITokenBudget(uuid4(), 10, session_factory)

    with pytest.raises(TenantAITokenBudgetExceeded):
        asyncio.run(budget.reserve([{"role": "user", "content": "hello"}], 10))

    session_factory.assert_not_called()


def test_ai_budget_settles_usage_and_releases_unused_reservation():
    async def run():
        tenant_id = uuid4()
        session = MagicMock(info={})
        result = MagicMock()
        result.scalar_one_or_none.return_value = tenant_id
        session.execute = AsyncMock(side_effect=[MagicMock(), result])
        session.commit = AsyncMock()
        budget = TenantAITokenBudget(tenant_id, 1000, MagicMock(return_value=SessionContext(session)))
        reservation = TokenReservation(date(2026, 12, 18), 300)

        await budget.settle(reservation, 74)

        statement = session.execute.await_args_list[1].args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "reserved_tokens" in sql and "used_tokens" in sql
        session.commit.assert_awaited_once()

    asyncio.run(run())


def test_ai_budget_rejects_negative_settlement():
    budget = TenantAITokenBudget(uuid4(), 1000, MagicMock())

    with pytest.raises(ValueError, match="cannot be negative"):
        asyncio.run(budget.settle(TokenReservation(date(2026, 12, 18), 5), -1))
