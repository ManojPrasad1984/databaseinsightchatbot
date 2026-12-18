import asyncio
from datetime import date

import pytest

from app.agents.chat_agent import answer_general_question
from app.infrastructure.database.tenant_ai_budget import TokenReservation
from app.providers.ai import AIProviderError


class Provider:
    def __init__(self, result="Hello!", error=None):
        self.result = result
        self.error = error
        self.messages = None
        self.last_token_count = 8

    async def complete(self, messages):
        self.messages = messages
        if self.error:
            raise self.error
        return self.result


class Budget:
    def __init__(self):
        self.reservation = TokenReservation(date(2026, 12, 18), 100)
        self.reserved = None
        self.settled = []

    async def reserve(self, messages, max_completion_tokens):
        self.reserved = (messages, max_completion_tokens)
        return self.reservation

    async def settle(self, reservation, actual_tokens):
        self.settled.append((reservation, actual_tokens))


def test_general_chat_receives_no_schema_context_and_records_provider_usage():
    async def run():
        provider = Provider("I am Database Insight AI.")
        answer, tokens = await answer_general_question(provider, "What is your name?")

        assert answer == "I am Database Insight AI."
        assert tokens == 8
        assert len(provider.messages) == 2
        assert "database access" in provider.messages[0]["content"]
        assert provider.messages[1]["content"] == "What is your name?"

    asyncio.run(run())


def test_general_chat_reserves_and_settles_tenant_ai_tokens():
    async def run():
        provider = Provider()
        budget = Budget()
        answer, tokens = await answer_general_question(provider, "Hello", budget, 250)

        assert answer == "Hello!"
        assert tokens == 8
        assert budget.reserved[1] == 250
        assert budget.settled == [(budget.reservation, 8)]

    asyncio.run(run())


def test_failed_general_chat_releases_reserved_tokens():
    async def run():
        provider = Provider(error=AIProviderError("private provider details"))
        budget = Budget()

        with pytest.raises(AIProviderError):
            await answer_general_question(provider, "Hello", budget)

        assert budget.settled == [(budget.reservation, 0)]

    asyncio.run(run())


def test_general_chat_does_not_ask_to_select_an_already_selected_source():
    async def run():
        provider = Provider()
        await answer_general_question(
            provider, "Sales summary please", data_source_selected=True
        )
        system = provider.messages[0]["content"]
        assert "never tell them to select one" in system
        assert "ask them to select a data source" not in system
        assert "read-only" in system

    asyncio.run(run())
