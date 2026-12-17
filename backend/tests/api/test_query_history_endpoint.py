import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx

from app.api.authentication import get_current_user
from app.api.dependencies import get_db_session
from app.infrastructure.database.models import QueryHistory, User
from app.main import app


def test_query_history_is_scoped_to_authenticated_user_and_tenant():
    async def run():
        tenant_id, user_id = uuid4(), uuid4()
        history = QueryHistory(
            id=uuid4(), tenant_id=tenant_id, user_id=user_id,
            question="Count orders", generated_sql="SELECT COUNT(*) FROM orders",
            execution_status="completed", created_at=datetime.now(timezone.utc),
        )
        result = MagicMock()
        result.scalars.return_value.all.return_value = [history]
        session = MagicMock()
        session.execute = AsyncMock(return_value=result)
        user = User(id=user_id, tenant_id=tenant_id, identity_provider="local", is_active=True)

        async def current_user_override():
            return user

        async def session_override():
            yield session

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/api/v1/queries/history?limit=10&offset=0")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["items"][0]["question"] == "Count orders"
        assert response.json()["items"][0]["generated_sql"] == "SELECT COUNT(*) FROM orders"
        query = str(session.execute.await_args.args[0])
        assert "query_history.tenant_id" in query
        assert "query_history.user_id" in query

    asyncio.run(run())


def test_query_history_rejects_unbounded_pagination():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), identity_provider="local", is_active=True)

        async def current_user_override():
            return user

        async def session_override():
            yield MagicMock()

        app.dependency_overrides[get_current_user] = current_user_override
        app.dependency_overrides[get_db_session] = session_override
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/api/v1/queries/history?limit=1000")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 422

    asyncio.run(run())
