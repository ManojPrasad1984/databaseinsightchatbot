import asyncio
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

from app.agents.query_agent import SchemaQueryAgent, _normalize_sqlserver_special_columns
from app.providers.ai import AIProviderError
from app.providers.embeddings import EmbeddingProviderError
from app.infrastructure.database.tenant_ai_budget import (
    TenantAITokenBudgetExceeded,
    TokenReservation,
)
from app.providers.schema_discovery import (
    ColumnMetadata,
    RelationMetadata,
    SchemaSnapshot,
)


class FixedProvider:
    def __init__(self, response: str | Exception):
        self.response = response
        self.messages = None
        self.last_token_count = None

    async def complete(self, messages):
        self.messages = messages
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def aclose(self):
        return None


class FixedEmbeddings:
    def __init__(self, vectors=None, error=None):
        self.vectors = vectors
        self.error = error
        self.texts = None

    async def embed(self, texts):
        self.texts = list(texts)
        if self.error:
            raise self.error
        return self.vectors

    async def aclose(self):
        return None


class FixedTokenBudget:
    def __init__(self, reject=False):
        self.reject = reject
        self.reservation = TokenReservation(date(2026, 12, 18), 321)
        self.messages = None
        self.max_completion_tokens = None
        self.settled = []

    async def reserve(self, messages, max_completion_tokens):
        self.messages = messages
        self.max_completion_tokens = max_completion_tokens
        if self.reject:
            raise TenantAITokenBudgetExceeded
        return self.reservation

    async def settle(self, reservation, actual_tokens):
        self.settled.append((reservation, actual_tokens))


def schema_snapshot():
    relation = RelationMetadata(
        schema="public",
        name="customers",
        kind="table",
        columns=(
            ColumnMetadata("id", "INTEGER", False, 1),
            ColumnMetadata("name", "TEXT", False, None),
        ),
        primary_key=("id",),
        foreign_keys=(),
        indexes=(),
    )
    return SchemaSnapshot("postgresql", ("public",), (relation,))


def test_agent_retrieves_schema_validates_and_executes_generated_sql():
    async def run():
        provider = FixedProvider("```sql\nSELECT id FROM customers\n```")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        execution = AsyncMock(
            return_value={
                "columns": ["id"],
                "rows": [{"id": 7}],
                "row_count": 1,
                "truncated": False,
            }
        )
        agent = SchemaQueryAgent(provider, engine, "postgresql", max_rows=10)

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await agent.run("List customer ids", schema_snapshot())

        assert result.status == "completed"
        assert result.generated_sql == "SELECT id FROM customers LIMIT 11"
        assert result.data["rows"] == [{"id": 7}]
        assert result.schema_relations == ("customers",)
        assert "SELECT *" in provider.messages[0]["content"]
        assert "TotalRows" in provider.messages[0]["content"]
        assert "STAsText()" in provider.messages[0]["content"]
        execution.assert_awaited_once_with(
            engine,
            "postgresql",
            "SELECT id FROM customers LIMIT 11",
            10,
            (("customers", "public"),),
            max_result_bytes=None,
            max_sql_ast_nodes=400,
            max_sql_joins=4,
            max_sql_subqueries=3,
        )

    asyncio.run(run())


def test_agent_rejects_unsafe_generated_sql_without_execution():
    async def run():
        provider = FixedProvider("DELETE FROM customers")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        agent = SchemaQueryAgent(provider, engine, "postgresql")
        execution = AsyncMock()

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await agent.run("Remove customers", schema_snapshot())

        assert result.status == "rejected"
        # The rejected statement is shown for troubleshooting, never executed.
        assert result.generated_sql == "DELETE FROM customers"
        assert "Only SELECT queries are allowed." in result.message
        execution.assert_not_awaited()

    asyncio.run(run())


def test_agent_requests_clarification_when_model_cannot_answer():
    async def run():
        provider = FixedProvider("NEEDS_CLARIFICATION")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        agent = SchemaQueryAgent(provider, engine, "postgresql")
        execution = AsyncMock()

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await agent.run("List the lunar launch dates", schema_snapshot())

        assert result.status == "clarification"
        assert result.data is None
        execution.assert_not_awaited()

    asyncio.run(run())


def test_sqlserver_special_type_column_is_converted_for_driver_results():
    relation = RelationMetadata(
        schema="Person",
        name="Address",
        kind="table",
        columns=(
            ColumnMetadata("AddressID", "int", False, 1),
            ColumnMetadata("SpatialLocation", "geography", True, None),
        ),
        primary_key=("AddressID",),
        foreign_keys=(),
        indexes=(),
    )

    sql = _normalize_sqlserver_special_columns(
        "SELECT TOP 10 AddressID, SpatialLocation FROM [Person].[Address]",
        (relation,),
    )

    assert "SpatialLocation.STAsText() AS [SpatialLocation]" in sql


def test_agent_returns_validated_sql_when_execution_fails():
    async def run():
        provider = FixedProvider("SELECT id FROM customers")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        execution = AsyncMock(side_effect=RuntimeError("database details stay hidden"))
        agent = SchemaQueryAgent(provider, engine, "postgresql", max_rows=10)

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await agent.run("List customer ids", schema_snapshot())

        assert result.status == "error"
        assert result.generated_sql == "SELECT id FROM customers LIMIT 11"
        assert "database details stay hidden" not in result.message

    asyncio.run(run())


def test_agent_fails_closed_if_generation_provider_is_unavailable():
    async def run():
        provider = FixedProvider(AIProviderError("hidden details"))
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        agent = SchemaQueryAgent(provider, engine, "postgresql")
        execution = AsyncMock()

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await agent.run("List customer ids", schema_snapshot())

        assert result.status == "error"
        assert "hidden details" not in result.message
        execution.assert_not_awaited()

    asyncio.run(run())


def test_agent_reserves_and_settles_tokens_for_cloud_generation():
    async def run():
        provider = FixedProvider("SELECT id FROM customers")
        token_budget = FixedTokenBudget()
        agent = SchemaQueryAgent(
            provider,
            MagicMock(),
            "postgresql",
            token_budget=token_budget,
            max_completion_tokens=150,
        )
        with patch(
            "app.agents.query_agent.execute_read_query",
            new=AsyncMock(return_value={"columns": ["id"], "rows": [], "row_count": 0, "truncated": False}),
        ):
            result = await agent.run("List customer ids", schema_snapshot())

        assert result.status == "completed"
        assert result.token_count == token_budget.reservation.tokens
        assert token_budget.max_completion_tokens == 150
        assert token_budget.messages[0]["role"] == "system"
        assert token_budget.settled == [(token_budget.reservation, 321)]

    asyncio.run(run())


def test_agent_does_not_call_the_model_after_daily_budget_is_exhausted():
    async def run():
        provider = FixedProvider("SELECT id FROM customers")
        token_budget = FixedTokenBudget(reject=True)
        agent = SchemaQueryAgent(
            provider,
            MagicMock(),
            "postgresql",
            token_budget=token_budget,
        )

        result = await agent.run("List customer ids", schema_snapshot())

        assert result.status == "budget_exceeded"
        assert provider.messages is None
        assert token_budget.settled == []

    asyncio.run(run())


def test_agent_rejects_blank_questions():
    async def run():
        provider = FixedProvider("SELECT 1")
        engine = MagicMock()
        agent = SchemaQueryAgent(provider, engine, "postgresql")

        try:
            await agent.run("   ", schema_snapshot())
        except ValueError as error:
            assert "blank" in str(error)
        else:
            raise AssertionError("blank question was accepted")

    asyncio.run(run())


def test_agent_uses_local_embeddings_to_retrieve_schema_semantically():
    async def run():
        inventory = RelationMetadata(
            schema="public",
            name="inventory",
            kind="table",
            columns=(ColumnMetadata("sku", "TEXT", False, 1),),
            primary_key=("sku",),
            foreign_keys=(),
            indexes=(),
        )
        snapshot = SchemaSnapshot("postgresql", ("public",), (inventory,))
        embeddings = FixedEmbeddings([[1.0, 0.0], [1.0, 0.0]])
        agent = SchemaQueryAgent(
            FixedProvider("SELECT sku FROM inventory"),
            MagicMock(),
            "postgresql",
            embedding_provider=embeddings,
        )

        retrieved = await agent._retrieve_schema({
            "question": "stock on hand",
            "schema": snapshot,
        })

        assert [relation.name for relation in retrieved["relations"]] == ["inventory"]
        assert embeddings.texts[0] == "stock on hand"
        assert "column sku type TEXT" in embeddings.texts[1]

    asyncio.run(run())


def test_agent_uses_persisted_schema_vectors_and_embeds_only_the_question():
    async def run():
        provider = FixedProvider("SELECT id FROM customers")
        embeddings = FixedEmbeddings([[1.0, 0.0]])
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        agent = SchemaQueryAgent(
            provider,
            engine,
            "postgresql",
            embedding_provider=embeddings,
            relation_embeddings=[[1.0, 0.0]],
        )

        with patch(
            "app.agents.query_agent.execute_read_query",
            new=AsyncMock(return_value={"columns": ["id"], "rows": [], "row_count": 0, "truncated": False}),
        ):
            result = await agent.run("List customer ids", schema_snapshot())

        assert result.status == "completed"
        assert embeddings.texts == ["List customer ids"]

    asyncio.run(run())


def test_agent_falls_back_to_lexical_retrieval_when_local_embeddings_are_down():
    async def run():
        embeddings = FixedEmbeddings(error=EmbeddingProviderError("offline"))
        agent = SchemaQueryAgent(
            FixedProvider("SELECT id FROM customers"),
            MagicMock(),
            "postgresql",
            embedding_provider=embeddings,
        )

        retrieved = await agent._retrieve_schema({
            "question": "customer names",
            "schema": schema_snapshot(),
        })

        assert [relation.name for relation in retrieved["relations"]] == ["customers"]

    asyncio.run(run())


def test_sql_prompt_includes_todays_date_for_relative_periods():
    async def run():
        provider = FixedProvider("NEEDS_CLARIFICATION")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        agent = SchemaQueryAgent(provider, engine, "postgresql")

        await agent.run("What were our sales last month?", schema_snapshot())

        from datetime import date

        prompt = provider.messages[1]["content"]
        assert f"Today's date: {date.today().isoformat()}" in prompt
        assert "fiscal-year or quota" in provider.messages[0]["content"]

    asyncio.run(run())


class SequenceProvider:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.last_token_count = 5

    async def complete(self, messages):
        self.calls.append(messages)
        return self.responses.pop(0)

    async def aclose(self):
        return None


def test_agent_retries_once_with_validator_feedback_after_a_rejected_query():
    async def run():
        provider = SequenceProvider("DELETE FROM customers", "SELECT id, name FROM customers")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        execution = AsyncMock(
            return_value={"columns": ["id"], "rows": [{"id": 1}], "row_count": 1, "truncated": False}
        )

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await SchemaQueryAgent(provider, engine, "postgresql").run(
                "List customers", schema_snapshot()
            )

        assert result.status == "completed"
        assert len(provider.calls) == 2
        retry_prompt = provider.calls[1][-1]["content"]
        assert "Only SELECT queries are allowed." in retry_prompt
        assert provider.calls[1][-2] == {"role": "assistant", "content": "DELETE FROM customers"}
        assert result.token_count == 10
        execution.assert_awaited_once()

    asyncio.run(run())


def test_agent_retries_twice_with_database_errors_then_stops():
    async def run():
        provider = SequenceProvider(
            "SELECT nme FROM customers",
            "SELECT name2 FROM customers",
            "SELECT name3 FROM customers",
            "SELECT name FROM customers",
        )
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        execution = AsyncMock(side_effect=RuntimeError('column "nme" does not exist'))

        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await SchemaQueryAgent(provider, engine, "postgresql").run(
                "List customer names", schema_snapshot()
            )

        assert result.status == "error"
        assert len(provider.calls) == 3
        assert 'column "nme" does not exist' in provider.calls[1][-1]["content"]
        # Database error text goes only to the model, never to the user.
        assert "nme" not in result.message
        assert execution.await_count == 3

    asyncio.run(run())


def test_agent_reconsiders_once_after_needs_clarification():
    async def run():
        provider = SequenceProvider("NEEDS_CLARIFICATION", "SELECT id, name FROM customers")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        execution = AsyncMock(
            return_value={"columns": ["id"], "rows": [{"id": 1}], "row_count": 1, "truncated": False}
        )
        with patch("app.agents.query_agent.execute_read_query", execution):
            result = await SchemaQueryAgent(provider, engine, "postgresql").run(
                "Who is our best customer?", schema_snapshot()
            )
        assert result.status == "completed"
        assert "Reconsider" in provider.calls[1][-1]["content"]

    asyncio.run(run())


def test_agent_stops_after_second_needs_clarification_and_offers_suggestions():
    async def run():
        provider = SequenceProvider("NEEDS_CLARIFICATION", "NEEDS_CLARIFICATION")
        engine = MagicMock()
        engine.dialect.name = "postgresql"
        result = await SchemaQueryAgent(provider, engine, "postgresql").run(
            "What is the weather in customers city?", schema_snapshot()
        )
        assert result.status == "clarification"
        # The "reconsider" prompt is sent only once.
        assert len(provider.calls) == 2
        assert "Show 10 rows from public.customers" in result.suggestions

    asyncio.run(run())
