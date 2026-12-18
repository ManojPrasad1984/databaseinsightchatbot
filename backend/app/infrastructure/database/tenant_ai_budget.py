"""Cross-replica, tenant-scoped daily AI token budget."""

from dataclasses import dataclass
from datetime import date
from typing import Any, Sequence
from uuid import UUID

from sqlalchemy import Date, cast, func, update
from sqlalchemy.dialects.postgresql import insert

from app.infrastructure.database.models import TenantAITokenUsage


class TenantAITokenBudgetExceeded(RuntimeError):
    """The tenant cannot reserve enough of its daily AI token allowance."""


@dataclass(frozen=True, slots=True)
class TokenReservation:
    usage_date: date
    tokens: int


def estimate_prompt_token_ceiling(messages: Sequence[dict[str, str]]) -> int:
    """Use UTF-8 byte length plus per-message overhead as a safe reservation."""
    return sum(len(message.get("content", "").encode("utf-8")) + 32 for message in messages)


class TenantAITokenBudget:
    """Atomically reserve and settle a tenant's UTC-day AI token allowance."""

    def __init__(self, tenant_id: UUID, daily_limit: int, session_factory: Any):
        if daily_limit < 1:
            raise ValueError("daily_limit must be positive.")
        self.tenant_id = tenant_id
        self.daily_limit = daily_limit
        self.session_factory = session_factory

    async def reserve(
        self,
        messages: Sequence[dict[str, str]],
        max_completion_tokens: int,
    ) -> TokenReservation:
        if max_completion_tokens < 1:
            raise ValueError("max_completion_tokens must be positive.")
        reservation = estimate_prompt_token_ceiling(messages) + max_completion_tokens
        if reservation > self.daily_limit:
            raise TenantAITokenBudgetExceeded

        table = TenantAITokenUsage.__table__
        utc_date = cast(func.timezone("UTC", func.now()), Date)
        statement = insert(TenantAITokenUsage).values(
            tenant_id=self.tenant_id,
            usage_date=utc_date,
            reserved_tokens=reservation,
            used_tokens=0,
        )
        excluded = statement.excluded
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.tenant_id, table.c.usage_date],
            set_={"reserved_tokens": table.c.reserved_tokens + excluded.reserved_tokens},
            where=(
                table.c.used_tokens
                + table.c.reserved_tokens
                + excluded.reserved_tokens
                <= self.daily_limit
            ),
        ).returning(table.c.usage_date)

        async with self.session_factory() as session:
            session.info["tenant_id"] = self.tenant_id
            await _set_rls_context(session, self.tenant_id)
            result = await session.execute(statement)
            usage_date = result.scalar_one_or_none()
            await session.commit()
        if usage_date is None:
            raise TenantAITokenBudgetExceeded
        return TokenReservation(usage_date=usage_date, tokens=reservation)

    async def settle(
        self,
        reservation: TokenReservation,
        actual_tokens: int,
    ) -> None:
        if actual_tokens < 0:
            raise ValueError("actual_tokens cannot be negative.")
        table = TenantAITokenUsage.__table__
        statement = (
            update(TenantAITokenUsage)
            .where(
                table.c.tenant_id == self.tenant_id,
                table.c.usage_date == reservation.usage_date,
                table.c.reserved_tokens >= reservation.tokens,
            )
            .values(
                reserved_tokens=table.c.reserved_tokens - reservation.tokens,
                used_tokens=table.c.used_tokens + actual_tokens,
            )
            .returning(table.c.tenant_id)
        )
        async with self.session_factory() as session:
            session.info["tenant_id"] = self.tenant_id
            await _set_rls_context(session, self.tenant_id)
            result = await session.execute(statement)
            settled = result.scalar_one_or_none()
            if settled is None:
                await session.rollback()
                raise RuntimeError("AI token budget reservation could not be settled.")
            await session.commit()


async def _set_rls_context(session: Any, tenant_id: UUID) -> None:
    from sqlalchemy import text

    await session.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.identity_lookup', 'off', true)"
        ),
        {"tenant_id": str(tenant_id)},
    )
