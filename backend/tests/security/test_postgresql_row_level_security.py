from datetime import datetime, timezone
from uuid import uuid4

import asyncio
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.engine import get_database_engine
from app.infrastructure.database.tenant_rate_limit import acquire_tenant_query_slot
from app.infrastructure.database.tenant_ai_budget import (
    TenantAITokenBudget,
    TenantAITokenBudgetExceeded,
)
from app.providers.schema_discovery import ColumnMetadata, RelationMetadata, SchemaSnapshot
from app.services.schema_embeddings import (
    ensure_relation_embeddings,
    find_semantic_relation_scores,
)


class _RollbackRlsFixture(Exception):
    """Force rollback of temporary rows created by the integration check."""


class _IntegrationEmbeddingProvider:
    model = "integration-768"

    async def embed(self, texts):
        return [[0.1] * 768 for _ in texts]


def test_postgresql_runtime_role_enforces_tenant_row_security():
    engine = get_database_engine()

    async def run_and_dispose():
        try:
            await _verify_row_security(engine)
        finally:
            await engine.dispose()

    asyncio.run(run_and_dispose())


async def _verify_row_security(engine):
    async with engine.connect() as connection:
        bypasses_rls = (
            await connection.execute(
                text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            )
        ).scalar_one()
        if bypasses_rls:
            pytest.skip("RLS integration requires a non-superuser, non-BYPASSRLS role")

        protected_tables = {
            "tenants",
            "users",
            "data_sources",
            "data_source_schema_snapshots",
            "schema_embeddings",
            "tenant_query_rate_windows",
            "tenant_ai_token_usage",
            "conversations",
            "messages",
            "query_history",
            "audit_logs",
        }
        table_policies = (
            await connection.execute(
                text(
                    "SELECT cls.relname, cls.relrowsecurity, cls.relforcerowsecurity "
                    "FROM pg_class AS cls JOIN pg_namespace AS ns ON ns.oid = cls.relnamespace "
                    "WHERE ns.nspname = current_schema() AND cls.relname IN "
                    "('tenants', 'users', 'data_sources', 'data_source_schema_snapshots', "
                    "'schema_embeddings', 'tenant_query_rate_windows', 'tenant_ai_token_usage', 'conversations', "
                    "'messages', 'query_history', 'audit_logs')"
                )
            )
        ).all()
        assert {row.relname for row in table_policies} == protected_tables
        assert all(row.relrowsecurity and row.relforcerowsecurity for row in table_policies)
        vector_index = await connection.scalar(
            text("SELECT to_regclass('ix_schema_embeddings_embedding_hnsw') IS NOT NULL")
        )
        assert vector_index is True
        await connection.commit()

        try:
            async with connection.begin():
                now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
                tenant_a, tenant_b = uuid4(), uuid4()
                await connection.execute(text("SELECT set_config('app.identity_lookup', 'on', true)"))
                for tenant_id in (tenant_a, tenant_b):
                    await connection.execute(
                        text(
                            "INSERT INTO tenants (id, name, slug, is_active, created_at, updated_at) "
                            "VALUES (:id, :name, :slug, true, :now, :now)"
                        ),
                        {"id": tenant_id, "name": "RLS test", "slug": f"rls-{tenant_id}", "now": now},
                    )

                await connection.execute(text("SELECT set_config('app.identity_lookup', 'off', true)"))
                source_ids = {tenant_a: uuid4(), tenant_b: uuid4()}
                for tenant_id in (tenant_a, tenant_b):
                    await connection.execute(
                        text("SELECT set_config('app.tenant_id', :tenant, true)"),
                        {"tenant": str(tenant_id)},
                    )
                    await _insert_source(connection, source_ids[tenant_id], tenant_id, now)
                    await connection.execute(
                        text(
                            "INSERT INTO schema_embeddings "
                            "(id, tenant_id, data_source_id, schema_hash, embedding_model, "
                            "relation_key, embedding, created_at) "
                            "VALUES (:id, :tenant, :source, :hash, 'test-model', "
                            "'public.customers', '[0.1, 0.2]', :now)"
                        ),
                        {
                            "id": uuid4(),
                            "tenant": tenant_id,
                            "source": source_ids[tenant_id],
                            "hash": "a" * 64,
                            "now": now,
                        },
                    )
                    await connection.execute(
                        text(
                            "INSERT INTO tenant_query_rate_windows "
                            "(tenant_id, window_start, request_count) "
                            "VALUES (:tenant, :now, 1)"
                        ),
                        {"tenant": tenant_id, "now": now},
                    )
                    await connection.execute(
                        text(
                            "INSERT INTO tenant_ai_token_usage "
                            "(tenant_id, usage_date, reserved_tokens, used_tokens) "
                            "VALUES (:tenant, CAST(timezone('UTC', now()) AS date), 10, 5)"
                        ),
                        {"tenant": tenant_id},
                    )

                await connection.execute(
                    text("SELECT set_config('app.tenant_id', :tenant, true)"),
                    {"tenant": str(tenant_a)},
                )
                visible = (
                    await connection.execute(text("SELECT id FROM data_sources"))
                ).scalars().all()
                assert visible == [source_ids[tenant_a]]
                visible_embeddings = (
                    await connection.execute(text("SELECT tenant_id FROM schema_embeddings"))
                ).scalars().all()
                assert visible_embeddings == [tenant_a]
                async with AsyncSession(
                    bind=connection,
                    join_transaction_mode="create_savepoint",
                ) as session:
                    semantic_scores = await find_semantic_relation_scores(
                        session,
                        tenant_a,
                        source_ids[tenant_a],
                        "a" * 64,
                        "test-model",
                        [0.1, 0.2],
                        max_results=10,
                    )
                assert semantic_scores == {"public.customers": 1.0}
                async with AsyncSession(
                    bind=connection,
                    join_transaction_mode="create_savepoint",
                ) as session:
                    snapshot = SchemaSnapshot(
                        "postgresql",
                        ("public",),
                        (
                            RelationMetadata(
                                "public", "products", "table",
                                (ColumnMetadata("id", "INTEGER", False, 1),),
                                ("id",), (), (),
                            ),
                        ),
                    )
                    await ensure_relation_embeddings(
                        session,
                        tenant_a,
                        source_ids[tenant_a],
                        "b" * 64,
                        snapshot,
                        _IntegrationEmbeddingProvider(),
                    )
                    vector_scores = await find_semantic_relation_scores(
                        session,
                        tenant_a,
                        source_ids[tenant_a],
                        "b" * 64,
                        "integration-768",
                        [0.1] * 768,
                    )
                assert vector_scores == {"public.products": 1.0}
                visible_rate_windows = (
                    await connection.execute(
                        text("SELECT tenant_id FROM tenant_query_rate_windows")
                    )
                ).scalars().all()
                assert visible_rate_windows == [tenant_a]
                visible_ai_usage = (
                    await connection.execute(
                        text("SELECT tenant_id FROM tenant_ai_token_usage")
                    )
                ).scalars().all()
                assert visible_ai_usage == [tenant_a]
                session_factory = lambda: AsyncSession(
                    bind=connection,
                    join_transaction_mode="create_savepoint",
                )
                ai_budget = TenantAITokenBudget(tenant_a, 70, session_factory)
                reservation = await ai_budget.reserve(
                    [{"role": "user", "content": "count rows"}],
                    max_completion_tokens=10,
                )
                await ai_budget.settle(reservation, actual_tokens=40)
                updated_usage = (
                    await connection.execute(
                        text(
                            "SELECT reserved_tokens, used_tokens FROM tenant_ai_token_usage "
                            "WHERE tenant_id = :tenant"
                        ),
                        {"tenant": tenant_a},
                    )
                ).one()
                assert updated_usage.reserved_tokens == 10
                assert updated_usage.used_tokens == 45
                with pytest.raises(TenantAITokenBudgetExceeded):
                    await ai_budget.reserve(
                        [{"role": "user", "content": "x"}],
                        max_completion_tokens=10,
                    )
                async with AsyncSession(
                    bind=connection,
                    join_transaction_mode="create_savepoint",
                ) as session:
                    assert await acquire_tenant_query_slot(session, tenant_a, 2) is True
                    assert await acquire_tenant_query_slot(session, tenant_a, 2) is False
                    await session.commit()
                hidden_update = await connection.execute(
                    text("UPDATE data_sources SET name = 'changed' WHERE id = :id"),
                    {"id": source_ids[tenant_b]},
                )
                assert hidden_update.rowcount == 0

                with pytest.raises(DBAPIError):
                    async with connection.begin_nested():
                        await _insert_source(connection, uuid4(), tenant_b, now)
                raise _RollbackRlsFixture
        except _RollbackRlsFixture:
            pass


async def _insert_source(connection, source_id, tenant_id, now):
    await connection.execute(
        text(
            "INSERT INTO data_sources "
            "(id, tenant_id, name, database_type, host, database_name, ssl_mode, "
            "is_active, read_only_required, created_at, updated_at) "
            "VALUES (:id, :tenant, 'test', 'postgresql', 'localhost', 'test', 'require', "
            "true, true, :now, :now)"
        ),
        {"id": source_id, "tenant": tenant_id, "now": now},
    )
