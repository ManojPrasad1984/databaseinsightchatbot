import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx

from app.api.authentication import get_current_user
from app.api.dependencies import get_db_session
from app.core.settings import get_settings
from app.infrastructure.database.models import DataSource, DataSourceSchemaSnapshot, User
from app.main import app
from app.providers.schema_discovery import ColumnMetadata, RelationMetadata, SchemaSnapshot


class SourceSession:
    def __init__(self, source):
        self.source = source
        self.statement = None
        self.committed = False
        self.added = []

    async def execute(self, statement):
        self.statement = statement
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.source
        return result

    async def scalars(self, statement):
        self.statement = statement
        return [self.source] if self.source else []

    async def scalar(self, statement):
        self.statement = statement
        return getattr(self, "schema_snapshot", None)

    async def commit(self):
        self.committed = True

    def add(self, instance):
        self.added.append(instance)

    async def flush(self):
        for instance in self.added:
            if getattr(instance, "id", None) is None:
                instance.id = uuid4()

    async def rollback(self):
        return None


def _source(tenant_id, source_id):
    return DataSource(
        id=source_id,
        tenant_id=tenant_id,
        name="warehouse",
        database_type="postgresql",
        host="private.internal",
        database_name="warehouse",
        username="read_only_user",
        secret_reference="env:WAREHOUSE_PASSWORD",
        ssl_mode="require",
        is_active=True,
        read_only_required=True,
    )


def _overrides(user, session):
    async def current_user():
        return user

    async def database_session():
        yield session

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_db_session] = database_session


def test_data_source_list_is_tenant_scoped_and_omits_connection_details():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id)
        session = SourceSession(_source(tenant_id, source_id))
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/api/v1/data-sources")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json() == {
            "items": [{"id": str(source_id), "name": "warehouse", "database_type": "postgresql", "is_active": True}],
            "can_manage": False,
        }
        assert "data_sources.tenant_id" in str(session.statement)
        assert "private.internal" not in response.text

    asyncio.run(run())


def test_admin_source_list_includes_disabled_sources_for_reactivation():
    async def run():
        tenant_id = uuid4()
        source = _source(tenant_id, uuid4())
        source.is_active = False
        user = User(id=uuid4(), tenant_id=tenant_id, is_tenant_admin=True)
        session = SourceSession(source)
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/api/v1/data-sources")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["can_manage"] is True
        assert response.json()["items"][0]["is_active"] is False
        assert "data_sources.tenant_id" in str(session.statement)
        assert "data_sources.is_active IS true" not in str(session.statement)

    asyncio.run(run())


def test_non_admin_cannot_create_data_source():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), is_tenant_admin=False)
        session = SourceSession(None)
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post("/api/v1/data-sources", json={
                    "name": "warehouse",
                    "database_type": "postgresql",
                    "host": "db.internal",
                    "database_name": "warehouse",
                    "username": "read_only_user",
                    "password_reference": "WAREHOUSE_PASSWORD",
                })
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 403
        assert session.added == []

    asyncio.run(run())


def test_tenant_admin_cannot_reference_a_secret_outside_tenant_allowlist():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), is_tenant_admin=True)
        session = SourceSession(None)
        _overrides(user, session)
        try:
            with (
                patch(
                    "app.api.v1.endpoints.data_sources.resolve_password",
                    side_effect=ValueError("not allowlisted"),
                ),
                patch("app.api.v1.endpoints.data_sources.create_source_engine") as create_engine,
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post("/api/v1/data-sources", json={
                        "name": "warehouse",
                        "database_type": "postgresql",
                        "host": "db.internal",
                        "database_name": "warehouse",
                        "username": "read_only_user",
                        "password_reference": "POSTGRES_PASSWORD",
                    })
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 422
        assert session.added == []
        create_engine.assert_not_called()

    asyncio.run(run())


def test_tenant_admin_refreshes_and_persists_a_new_schema_snapshot():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, is_tenant_admin=True)
        session = SourceSession(_source(tenant_id, source_id))
        snapshot = SchemaSnapshot(
            dialect="mssql",
            schemas=("Person",),
            relations=(RelationMetadata(
                schema="Person", name="Person", kind="table",
                columns=(ColumnMetadata("FirstName", "nvarchar", False, None),
                         ColumnMetadata("LastName", "nvarchar", False, None)),
                primary_key=("BusinessEntityID",), foreign_keys=(), indexes=(),
            ),),
        )
        _overrides(user, session)
        engine = MagicMock()
        engine.dispose = AsyncMock()
        try:
            with (
                patch("app.api.v1.endpoints.data_sources.get_settings", return_value=MagicMock(environment="local", security=MagicMock(allowed_source_endpoints=[]))),
                patch("app.api.v1.endpoints.data_sources.settings_from_data_source", return_value=MagicMock(host="private.internal", port=1433, database_type="sqlserver")),
                patch("app.api.v1.endpoints.data_sources.validate_source_host_policy"),
                patch("app.api.v1.endpoints.data_sources.create_source_engine", return_value=engine),
                patch("app.api.v1.endpoints.data_sources.discover_source_schema", new=AsyncMock(return_value=snapshot)),
                patch("app.api.v1.endpoints.data_sources.persist_schema_snapshot", new=AsyncMock(return_value=uuid4())) as persist,
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(f"/api/v1/data-sources/{source_id}/schema/refresh")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["schema"]["relations"][0]["columns"][0]["name"] == "FirstName"
        assert "data_sources.tenant_id" in str(session.statement)
        assert session.committed
        assert any(getattr(item, "event_type", None) == "data_source.schema_refreshed" for item in session.added)
        persist.assert_awaited_once()
        engine.dispose.assert_awaited_once()

    asyncio.run(run())


def test_non_admin_cannot_refresh_schema():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), is_tenant_admin=False)
        session = SourceSession(None)
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(f"/api/v1/data-sources/{uuid4()}/schema/refresh")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 403
        assert session.added == []

    asyncio.run(run())


def test_tenant_admin_creates_only_after_source_schema_is_validated():
    async def run():
        tenant_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, is_tenant_admin=True)
        session = SourceSession(None)
        engine = MagicMock()
        engine.dispose = AsyncMock()
        snapshot = SchemaSnapshot("postgresql", ("public",), ())
        snapshot_id = uuid4()
        _overrides(user, session)
        try:
            with (
                patch("app.api.v1.endpoints.data_sources.resolve_password"),
                patch("app.api.v1.endpoints.data_sources.create_source_engine", return_value=engine),
                patch(
                    "app.api.v1.endpoints.data_sources.discover_source_schema",
                    new=AsyncMock(return_value=snapshot),
                ),
                patch(
                    "app.api.v1.endpoints.data_sources.persist_schema_snapshot",
                    new=AsyncMock(return_value=snapshot_id),
                ),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post("/api/v1/data-sources", json={
                        "name": "warehouse",
                        "database_type": "postgresql",
                        "host": "db.internal",
                        "port": 5432,
                        "database_name": "warehouse",
                        "username": "read_only_user",
                        "password_reference": "env:WAREHOUSE_PASSWORD",
                        "ssl_mode": "verify-full",
                    })
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 201
        payload = response.json()
        assert payload["schema_snapshot_id"] == str(snapshot_id)
        assert "password_reference" not in payload
        assert session.committed
        registered = session.added[0]
        assert registered.tenant_id == tenant_id
        assert registered.read_only_required is True
        assert registered.ssl_mode == "verify-full"
        audit = session.added[1]
        assert audit.event_type == "data_source.created"
        assert audit.tenant_id == tenant_id
        assert audit.actor_user_id == user.id
        assert "password" not in str(audit.details).casefold()
        engine.dispose.assert_awaited_once()

    asyncio.run(run())


def test_nonlocal_source_registration_requires_an_approved_host():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), is_tenant_admin=True)
        session = SourceSession(None)
        _overrides(user, session)
        try:
            with (
                patch("app.api.v1.endpoints.data_sources.get_settings") as settings_mock,
                patch("app.api.v1.endpoints.data_sources.resolve_password"),
                patch("app.api.v1.endpoints.data_sources.create_source_engine") as create_engine,
            ):
                settings_mock.return_value = get_settings("production")
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post("/api/v1/data-sources", json={
                        "name": "warehouse",
                        "database_type": "postgresql",
                        "host": "db.internal",
                        "database_name": "warehouse",
                        "username": "reader",
                        "password_reference": "WAREHOUSE_PASSWORD",
                    })
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 422
        assert session.added == []
        create_engine.assert_not_called()

    asyncio.run(run())


def test_schema_endpoint_returns_saved_tenant_schema_without_rediscovery():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        snapshot_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id)
        session = SourceSession(_source(tenant_id, source_id))
        snapshot = SchemaSnapshot("postgresql", ("public",), ())
        session.schema_snapshot = DataSourceSchemaSnapshot(
            id=snapshot_id,
            tenant_id=tenant_id,
            data_source_id=source_id,
            schema_hash="schema-hash",
            relation_count=0,
            schema_json=snapshot.to_dict(),
        )
        _overrides(user, session)
        try:
            with (
                patch("app.api.v1.endpoints.data_sources.create_source_engine") as create_engine,
                patch("app.api.v1.endpoints.data_sources.discover_source_schema") as discover_schema,
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.get(f"/api/v1/data-sources/{source_id}/schema")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        payload = response.json()
        assert payload["snapshot_id"] == str(snapshot_id)
        assert payload["schema"]["dialect"] == "postgresql"
        assert payload["schema_hash"] == "schema-hash"
        assert "data_source_schema_snapshots.tenant_id" in str(session.statement)
        assert not session.committed
        assert session.added == []
        create_engine.assert_not_called()
        discover_schema.assert_not_called()

    asyncio.run(run())


def test_schema_endpoint_hides_sources_owned_by_another_tenant():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4())
        session = SourceSession(None)
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(f"/api/v1/data-sources/{uuid4()}/schema")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 404
        assert response.json()["detail"] == "Data source was not found."

    asyncio.run(run())


def test_tenant_admin_can_soft_disable_source_and_audit_without_credentials():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        user = User(id=uuid4(), tenant_id=tenant_id, is_tenant_admin=True)
        source = _source(tenant_id, source_id)
        session = SourceSession(source)
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.patch(
                    f"/api/v1/data-sources/{source_id}", json={"is_active": False}
                )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["is_active"] is False
        assert source.is_active is False
        assert session.committed
        audit = session.added[0]
        assert audit.event_type == "data_source.deactivated"
        assert audit.tenant_id == tenant_id
        assert audit.actor_user_id == user.id
        assert audit.resource_id == source_id
        assert "password" not in str(audit.details).casefold()
        assert "data_sources.tenant_id" in str(session.statement)

    asyncio.run(run())


def test_non_admin_cannot_change_source_status():
    async def run():
        user = User(id=uuid4(), tenant_id=uuid4(), is_tenant_admin=False)
        session = SourceSession(_source(user.tenant_id, uuid4()))
        _overrides(user, session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.patch(
                    f"/api/v1/data-sources/{session.source.id}", json={"is_active": False}
                )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 403
        assert session.added == []
        assert not session.committed

    asyncio.run(run())
