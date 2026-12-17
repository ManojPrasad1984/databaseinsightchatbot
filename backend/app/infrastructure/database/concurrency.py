"""Cross-process query admission using PostgreSQL transaction locks."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_LOCK_NAMESPACE = 1_145_657_673  # Stable namespace derived from "DIAI".


async def acquire_global_query_slot(session: AsyncSession, max_slots: int) -> bool:
    """Take one shared query slot, held until the platform transaction ends."""
    if max_slots < 1:
        raise ValueError("max_slots must be positive.")
    for slot in range(max_slots):
        acquired = await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:namespace, :slot)"),
            {"namespace": _LOCK_NAMESPACE, "slot": slot},
        )
        if acquired:
            return True
    return False
