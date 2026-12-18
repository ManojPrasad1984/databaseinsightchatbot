"""Small TTL cache and in-flight coalescing for repeated identical requests."""

import asyncio
import copy
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID


class QueryResponseCache:
    """Per-process cache keyed by identity, source and normalized question."""

    def __init__(self, max_entries: int = 256) -> None:
        self.max_entries = max_entries
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[Any]] = {}

    @staticmethod
    def key(
        tenant_id: UUID,
        user_id: UUID,
        source_id: UUID | None,
        question: str,
    ) -> str:
        payload = "\0".join(
            [
                str(tenant_id),
                str(user_id),
                str(source_id or "general"),
                " ".join(question.casefold().split()),
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    async def get_or_create(
        self,
        key: str,
        ttl_seconds: int,
        factory: Callable[[], Awaitable[Any]],
    ) -> Any:
        if ttl_seconds <= 0:
            return await factory()

        now = time.monotonic()
        for cache_key, (expires_at, _) in list(self._entries.items()):
            if expires_at <= now:
                self._entries.pop(cache_key, None)
        cached = self._entries.get(key)
        if cached is not None:
            self._entries.move_to_end(key)
            return copy.deepcopy(cached[1])

        task = self._inflight.get(key)
        if task is None:
            async def compute() -> Any:
                try:
                    result = await factory()
                    if getattr(result, "status", None) in {"completed", "answered"}:
                        self._entries[key] = (time.monotonic() + ttl_seconds, copy.deepcopy(result))
                        self._entries.move_to_end(key)
                        while len(self._entries) > self.max_entries:
                            self._entries.popitem(last=False)
                    return result
                finally:
                    self._inflight.pop(key, None)

            task = asyncio.create_task(compute())
            self._inflight[key] = task
        return await task


query_response_cache = QueryResponseCache()
