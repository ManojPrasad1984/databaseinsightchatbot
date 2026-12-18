import asyncio
from types import SimpleNamespace
from uuid import uuid4

from app.services.query_response_cache import QueryResponseCache


def test_query_cache_reuses_a_recent_success_for_same_identity_source_and_question():
    async def run():
        cache = QueryResponseCache()
        tenant_id, user_id, source_id = uuid4(), uuid4(), uuid4()
        first_key = cache.key(tenant_id, user_id, source_id, " Count customers ")
        second_key = cache.key(tenant_id, user_id, source_id, "count   CUSTOMERS")
        calls = 0

        async def factory():
            nonlocal calls
            calls += 1
            return SimpleNamespace(status="completed", message="cached answer")

        first = await cache.get_or_create(first_key, 15, factory)
        second = await cache.get_or_create(second_key, 15, factory)

        assert first.message == second.message == "cached answer"
        assert calls == 1
        assert first_key == second_key

    asyncio.run(run())


def test_query_cache_coalesces_concurrent_identical_requests():
    async def run():
        cache = QueryResponseCache()
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def factory():
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return SimpleNamespace(status="answered", message="hello")

        first = asyncio.create_task(cache.get_or_create("same-key", 15, factory))
        await started.wait()
        second = asyncio.create_task(cache.get_or_create("same-key", 15, factory))
        release.set()
        one, two = await asyncio.gather(first, second)

        assert one.message == two.message == "hello"
        assert calls == 1

    asyncio.run(run())
