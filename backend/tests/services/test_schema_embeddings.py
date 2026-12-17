import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.providers.schema_discovery import ColumnMetadata, RelationMetadata, SchemaSnapshot
from app.services.schema_embeddings import get_or_create_relation_embeddings


class FakeEmbeddingProvider:
    model = "local-test-model"

    def __init__(self):
        self.embed = AsyncMock(return_value=[[0.1, 0.2], [0.3, 0.4]])


def _snapshot():
    return SchemaSnapshot(
        "postgresql",
        ("public",),
        tuple(
            RelationMetadata(
                schema="public",
                name=name,
                kind="table",
                columns=(ColumnMetadata("id", "INTEGER", False, 1),),
                primary_key=("id",),
                foreign_keys=(),
                indexes=(),
            )
            for name in ("customers", "orders")
        ),
    )


def test_relation_embeddings_are_persisted_with_tenant_and_schema_keys():
    async def run():
        tenant_id, source_id = uuid4(), uuid4()
        session = MagicMock()
        session.scalars = AsyncMock(return_value=[])
        session.execute = AsyncMock()
        provider = FakeEmbeddingProvider()

        vectors = await get_or_create_relation_embeddings(
            session, tenant_id, source_id, "a" * 64, _snapshot(), provider
        )

        assert vectors == [[0.1, 0.2], [0.3, 0.4]]
        provider.embed.assert_awaited_once()
        embedded_documents = provider.embed.await_args.args[0]
        assert len(embedded_documents) == 2
        assert "column id" in embedded_documents[0]
        assert "rows" not in embedded_documents[0]
        statement = session.execute.await_args.args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT ON CONSTRAINT uq_schema_embeddings_source_version_model_relation DO NOTHING" in sql
        assert tenant_id in statement.compile(dialect=postgresql.dialect()).params.values()

    asyncio.run(run())


def test_relation_embeddings_reuse_cached_vectors_without_reembedding():
    async def run():
        cached = [
            SimpleNamespace(relation_key="public.customers", embedding=[0.1, 0.2]),
            SimpleNamespace(relation_key="public.orders", embedding=[0.3, 0.4]),
        ]
        session = MagicMock()
        session.scalars = AsyncMock(return_value=cached)
        session.execute = AsyncMock()
        provider = FakeEmbeddingProvider()

        vectors = await get_or_create_relation_embeddings(
            session, uuid4(), uuid4(), "a" * 64, _snapshot(), provider
        )

        assert vectors == [[0.1, 0.2], [0.3, 0.4]]
        provider.embed.assert_not_awaited()
        session.execute.assert_not_awaited()

    asyncio.run(run())
