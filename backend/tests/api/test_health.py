import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.api.dependencies import get_db_session
from app.main import app


class ReadinessSession:
    def __init__(self, privileged=False):
        self.privileged = privileged
        self.calls = 0

    async def execute(self, statement):
        del statement
        self.calls += 1
        result = MagicMock()
        if self.calls == 1:
            result.scalar_one.return_value = 1
        else:
            result.scalar_one_or_none.return_value = self.privileged
        return result


def test_production_readiness_rejects_superuser_or_bypass_rls_role():
    async def run():
        session = ReadinessSession(privileged=True)

        async def database_session():
            yield session

        app.dependency_overrides[get_db_session] = database_session
        try:
            with (
                patch("app.api.v1.endpoints.health.get_settings") as get_settings,
                patch("app.api.v1.endpoints.health.validate_runtime_configuration", new=AsyncMock()),
            ):
                get_settings.return_value = MagicMock(
                    environment="production",
                    app=SimpleNamespace(name="Database Insight AI", version="1.0"),
                )
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.get("/api/v1/health/ready")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 503
        assert "tenant isolation" in response.json()["detail"]
        assert session.calls == 2

    asyncio.run(run())


def test_production_readiness_accepts_restricted_database_role():
    async def run():
        session = ReadinessSession(privileged=False)

        async def database_session():
            yield session

        app.dependency_overrides[get_db_session] = database_session
        try:
            with (
                patch("app.api.v1.endpoints.health.get_settings") as get_settings,
                patch("app.api.v1.endpoints.health.validate_runtime_configuration", new=AsyncMock()),
            ):
                get_settings.return_value = MagicMock(
                    environment="production",
                    app=SimpleNamespace(name="Database Insight AI", version="1.0"),
                )
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.get("/api/v1/health/ready")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["status"] == "ready"

    asyncio.run(run())
