import asyncio
from unittest.mock import AsyncMock

from app.infrastructure.database.concurrency import acquire_global_query_slot


def test_shared_slot_acquisition_tries_slots_until_one_is_available():
    async def run():
        session = AsyncMock()
        session.scalar = AsyncMock(side_effect=[False, True])

        acquired = await acquire_global_query_slot(session, 4)

        assert acquired is True
        assert session.scalar.await_count == 2
        first_params = session.scalar.await_args_list[0].args[1]
        second_params = session.scalar.await_args_list[1].args[1]
        assert first_params["namespace"] == second_params["namespace"]
        assert first_params["slot"] == 0
        assert second_params["slot"] == 1

    asyncio.run(run())


def test_shared_slot_acquisition_rejects_when_all_slots_are_occupied():
    async def run():
        session = AsyncMock()
        session.scalar = AsyncMock(return_value=False)

        acquired = await acquire_global_query_slot(session, 3)

        assert acquired is False
        assert session.scalar.await_count == 3

    asyncio.run(run())
