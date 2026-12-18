"""Low-context LLM responses that do not connect to tenant data sources."""

from app.infrastructure.database.tenant_ai_budget import (
    TenantAITokenBudget,
    TokenReservation,
)
from app.providers.ai import ChatProvider


async def answer_general_question(
    provider: ChatProvider,
    question: str,
    token_budget: TenantAITokenBudget | None = None,
    max_completion_tokens: int = 500,
    data_source_selected: bool = False,
) -> tuple[str, int | None]:
    """Answer general conversation without schema context or SQL tools."""

    if data_source_selected:
        data_hint = (
            "The user already has a data source selected, so never tell them to select one. For a "
            "question that needs their data, briefly ask them to rephrase it as a specific data "
            "question that names what to measure and the period, for example 'Total sales by month "
            "for 2024'. "
        )
    else:
        data_hint = (
            "For a question that needs their data, briefly ask them to select a data source and "
            "ask a data question. "
        )
    messages = [
        {
            "role": "system",
            "content": (
                "You are Database Insight AI, a concise assistant for a database analytics app. "
                "Answer general questions helpfully. This chat has no database access: never claim "
                "to know the user's identity, schema, records, or private data. "
                + data_hint
                + "The app is read-only: never offer to delete, change, or add records, and never "
                "suggest rewording such a request. Do not generate SQL in this chat."
            ),
        },
        {"role": "user", "content": question},
    ]
    reservation: TokenReservation | None = None
    answer_succeeded = False
    token_count: int | None = None
    if token_budget is not None:
        reservation = await token_budget.reserve(messages, max_completion_tokens)
    try:
        answer = await provider.complete(messages)
        answer_succeeded = True
        usage = getattr(provider, "last_token_count", None)
        if isinstance(usage, int) and not isinstance(usage, bool) and usage >= 0:
            token_count = usage
        elif reservation is not None:
            token_count = reservation.tokens
        return answer, token_count
    finally:
        if reservation is not None and token_budget is not None:
            await token_budget.settle(
                reservation,
                token_count if answer_succeeded and token_count is not None else 0,
            )
