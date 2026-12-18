import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from app.agents.query_agent import QueryAgentResult
from app.api.authentication import get_current_user
from app.api.dependencies import get_db_session
from app.api.v1.endpoints.queries import QueryResponse
from app.infrastructure.database.models import DataSource, QueryHistory, User
from app.main import app
from app.services.question_routing import QuestionRoute


class FakeSession:
    def __init__(self, source, global_slot=True):
        self.source = source
        self.global_slot = global_slot
        self.info = {}
        self.statement = None
        self.statements = []
        self.lock_statement = None
        self.records = []

    async def execute(self, statement, params=None):
        self.statement = statement
        self.statements.append(statement)
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.source
        return result

    async def scalar(self, statement, params=None):
        self.lock_statement = (statement, params)
        return self.global_slot

    def add(self, record):
        self.records.append(record)
        if isinstance(record, QueryHistory) and record.id is None:
            record.id = uuid4()

    async def flush(self):
        return None

    async def commit(self):
        return None


def _source(tenant_id, source_id):
    return DataSource(
        id=source_id,
        tenant_id=tenant_id,
        name="warehouse",
        database_type="postgresql",
        host="localhost",
        database_name="warehouse",
        username="read_only_user",
        secret_reference="env:WAREHOUSE_PASSWORD",
        ssl_mode="require",
        is_active=True,
        read_only_required=True,
    )


def test_query_endpoint_runs_and_persists_a_tenant_scoped_query():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        snapshot_id = uuid4()
        user = User(
            id=uuid4(),
            tenant_id=tenant_id,
            identity_provider="local",
            is_active=True,
        )
        session = FakeSession(_source(tenant_id, source_id))
        engine = MagicMock()
        engine.dispose = AsyncMock()
        model = MagicMock()
        model.aclose = AsyncMock()

        class FakeAgent:
            def __init__(self, *args, **kwargs):
                pass

            async def run(self, question, schema):
                assert question == "Count active customers"
                assert schema == "schema"
                return QueryAgentResult(
                    status="completed",
                    message="Returned 1 row(s).",
                    generated_sql="SELECT COUNT(*) FROM customers",
                    data={
                        "columns": ["count"],
                        "rows": [{"count": 12}],
                        "row_count": 1,
                        "truncated": False,
                    },
                    schema_relations=("customers",),
                    token_count=48,
                )

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with (
                patch("app.api.v1.endpoints.queries.create_source_engine", return_value=engine),
                patch(
                    "app.api.v1.endpoints.queries.discover_source_schema",
                    new=AsyncMock(return_value="schema"),
                ),
                patch(
                    "app.api.v1.endpoints.queries.get_latest_schema_snapshot",
                    new=AsyncMock(return_value=None),
                ),
                patch(
                    "app.api.v1.endpoints.queries.persist_schema_snapshot",
                    new=AsyncMock(return_value=snapshot_id),
                ),
                patch("app.api.v1.endpoints.queries.create_ai_provider", return_value=model),
                patch("app.api.v1.endpoints.queries.SchemaQueryAgent", FakeAgent),
                    patch(
                        "app.api.v1.endpoints.queries.acquire_tenant_query_slot",
                        new=AsyncMock(return_value=True),
                    ),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={
                            "data_source_id": str(source_id),
                            "question": "Count active customers",
                        },
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["schema_snapshot_id"] == str(snapshot_id)
        assert payload["data"]["rows"] == [{"count": 12}]
        assert payload["ai_tokens_used"] == 48
        assert len(session.records) == 1
        history = session.records[0]
        assert history.tenant_id == tenant_id
        assert history.user_id == user.id
        assert history.data_source_id == source_id
        assert history.question == "Count active customers"
        assert history.generated_sql == "SELECT COUNT(*) FROM customers"
        assert history.ai_tokens_used == 48
        assert any("data_sources.tenant_id" in str(statement) for statement in session.statements)
        assert "pg_try_advisory_xact_lock" in str(session.lock_statement[0])
        engine.dispose.assert_awaited_once()
        model.aclose.assert_awaited_once()

    asyncio.run(run())


def test_query_endpoint_uses_ai_intent_fallback_for_plain_english_data_question():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, identity_provider="local", is_active=True)
        session = FakeSession(_source(tenant_id, source_id))
        classifier = MagicMock()
        classifier.aclose = AsyncMock()
        expected = QueryResponse(
            query_id=uuid4(),
            status="completed",
            message="Returned 3 rows.",
            ai_tokens_used=40,
            generated_sql="SELECT ...",
            data={"columns": [], "rows": [], "row_count": 3, "truncated": False},
        )

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with (
                patch("app.api.v1.endpoints.queries.create_ai_provider", return_value=classifier),
                patch(
                    "app.api.v1.endpoints.queries.classify_question_with_ai",
                    new=AsyncMock(return_value=(QuestionRoute.DATA, 4)),
                ) as classify,
                patch(
                    "app.api.v1.endpoints.queries._run_query",
                    new=AsyncMock(return_value=expected),
                ) as run_query,
                patch(
                    "app.api.v1.endpoints.queries.acquire_tenant_query_slot",
                    new=AsyncMock(return_value=True),
                ),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={
                            "data_source_id": str(source_id),
                            "question": "Is there anyone living in Bothell?",
                        },
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["status"] == "completed"
        assert response.json()["ai_tokens_used"] == 44
        classify.assert_awaited_once()
        run_query.assert_awaited_once()
        assert run_query.await_args.args[3].id == source_id
        classifier.aclose.assert_awaited_once()

    asyncio.run(run())


def test_query_endpoint_returns_429_when_shared_query_slots_are_full():
    async def run():
        tenant_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, identity_provider="local", is_active=True)
        session = FakeSession(_source(tenant_id, uuid4()), global_slot=False)

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with patch(
                "app.api.v1.endpoints.queries.acquire_tenant_query_slot",
                new=AsyncMock(return_value=True),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={"data_source_id": str(session.source.id), "question": "Show customers"},
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 429
        assert response.headers["retry-after"] == "1"
        assert session.records == []
        assert session.lock_statement is not None

    asyncio.run(run())


def test_query_endpoint_enforces_tenant_query_rate_limit():
    async def run():
        tenant_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, identity_provider="local", is_active=True)
        session = FakeSession(_source(tenant_id, uuid4()))

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with patch(
                "app.api.v1.endpoints.queries.acquire_tenant_query_slot",
                new=AsyncMock(return_value=False),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={
                            "data_source_id": str(session.source.id),
                            "question": "List customers",
                        },
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 429
        assert response.headers["retry-after"] == "60"
        assert "rate limit" in response.json()["detail"]
        assert session.records == []
        assert session.lock_statement is None

    asyncio.run(run())


def test_query_endpoint_does_not_disclose_cross_tenant_sources():
    async def run():
        user = User(
            id=uuid4(),
            tenant_id=uuid4(),
            identity_provider="local",
            is_active=True,
        )
        session = FakeSession(None)

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/api/v1/queries",
                    json={"data_source_id": str(uuid4()), "question": "Show customers"},
                )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 404
        assert response.json()["detail"] == "Data source was not found."
        assert session.records == []

    asyncio.run(run())


def test_query_endpoint_requires_authentication():
    async def run():
        app.dependency_overrides.clear()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/queries",
                json={"data_source_id": str(uuid4()), "question": "List customers"},
            )

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    asyncio.run(run())


def test_general_chat_answers_without_selecting_or_connecting_to_a_data_source():
    async def run():
        tenant_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, identity_provider="local", is_active=True)
        session = FakeSession(None)
        provider = MagicMock()
        provider.aclose = AsyncMock()

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with (
                patch("app.api.v1.endpoints.queries.create_ai_provider", return_value=provider),
                patch(
                    "app.api.v1.endpoints.queries.answer_general_question",
                    new=AsyncMock(return_value=("I'm Database Insight AI.", 12)),
                ),
                patch(
                    "app.api.v1.endpoints.queries.acquire_tenant_query_slot",
                    new=AsyncMock(return_value=True),
                ),
                patch("app.api.v1.endpoints.queries.create_source_engine") as source_engine,
                patch("app.api.v1.endpoints.queries.discover_source_schema") as discover_schema,
                patch("app.api.v1.endpoints.queries.SchemaQueryAgent") as sql_agent,
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={"question": "Hi, what is your name?"},
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["status"] == "answered"
        assert response.json()["message"] == "I'm Database Insight AI."
        assert session.records[0].data_source_id is None
        assert session.records[0].execution_status == "answered"
        source_engine.assert_not_called()
        discover_schema.assert_not_called()
        sql_agent.assert_not_called()
        provider.aclose.assert_awaited_once()

    asyncio.run(run())


def test_data_question_without_source_is_rejected_before_any_query_work():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), identity_provider="local", is_active=True)
        session = FakeSession(None)

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/api/v1/queries",
                    json={"question": "How many rows are in each table?"},
                )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 422
        assert "Select a data source" in response.json()["detail"]
        assert session.records == []

    asyncio.run(run())


def test_query_endpoint_rejects_work_when_concurrency_slots_are_full():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        user = User(
            id=uuid4(),
            tenant_id=tenant_id,
            identity_provider="local",
            is_active=True,
        )
        session = FakeSession(_source(tenant_id, source_id))

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with patch(
                "app.api.v1.endpoints.queries._query_slots",
                asyncio.Semaphore(0),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={
                            "data_source_id": str(source_id),
                            "question": "List customers",
                        },
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 429
        assert response.headers["retry-after"] == "1"
        assert session.records == []

    asyncio.run(run())


def test_write_request_gets_a_fixed_read_only_refusal_without_any_ai_call():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), identity_provider="local", is_active=True)
        session = FakeSession(None)

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            with (
                patch("app.api.v1.endpoints.queries.create_ai_provider") as create_provider,
                patch(
                    "app.api.v1.endpoints.queries.acquire_tenant_query_slot",
                    new=AsyncMock(return_value=True),
                ),
                patch("app.api.v1.endpoints.queries.SchemaQueryAgent") as sql_agent,
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/v1/queries",
                        json={"question": "Delete all orders from 2011"},
                    )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "answered"
        assert "read-only" in body["message"]
        assert "ask to view or count" in body["message"]
        create_provider.assert_not_called()
        sql_agent.assert_not_called()
        assert session.records[0].execution_status == "answered"

    asyncio.run(run())
