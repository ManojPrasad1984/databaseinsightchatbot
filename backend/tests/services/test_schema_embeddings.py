import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.providers.embeddings import EmbeddingProviderError
from app.providers.schema_discovery import ColumnMetadata, RelationMetadata, SchemaSnapshot
from app.services.schema_embeddings import ensure_relation_embeddings, find_semantic_relation_scores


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

        await ensure_relation_embeddings(
            session, tenant_id, source_id, "a" * 64, _snapshot(), provider
        )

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
            "public.customers",
            "public.orders",
        ]
        session = MagicMock()
        session.scalars = AsyncMock(return_value=cached)
        session.execute = AsyncMock()
        provider = FakeEmbeddingProvider()

        await ensure_relation_embeddings(
            session, uuid4(), uuid4(), "a" * 64, _snapshot(), provider
        )

        provider.embed.assert_not_awaited()
        session.execute.assert_not_awaited()

    asyncio.run(run())


def test_semantic_scores_use_tenant_scoped_vector_distance_ordering():
    async def run():
        tenant_id, source_id = uuid4(), uuid4()
        session = MagicMock()
        result = MagicMock()
        result.all.return_value = [("public.orders", 0.93)]
        session.execute = AsyncMock(return_value=result)

        scores = await find_semantic_relation_scores(
            session,
            tenant_id,
            source_id,
            "a" * 64,
            "embeddinggemma",
            [0.1, 0.2],
        )

        assert scores == {"public.orders": 0.93}
        statement = session.execute.await_args.args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "<=>" in sql
        assert "ORDER BY schema_embeddings.embedding <=>" in sql
        assert "schema_embeddings.tenant_id" in sql
        assert tenant_id in statement.compile(dialect=postgresql.dialect()).params.values()

    asyncio.run(run())


def test_default_768_dimension_search_targets_partial_hnsw_index():
    async def run():
        session = MagicMock()
        result = MagicMock()
        result.all.return_value = []
        session.execute = AsyncMock(return_value=result)

        await find_semantic_relation_scores(
            session,
            uuid4(),
            uuid4(),
            "a" * 64,
            "embeddinggemma",
            [0.1] * 768,
        )

        statement = session.execute.await_args.args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "CAST(schema_embeddings.embedding AS VECTOR(768)) <=>" in sql
        assert "vector_dims(schema_embeddings.embedding) =" in sql

    asyncio.run(run())


def test_relation_embedding_dimension_is_bounded_for_hnsw_indexing():
    async def run():
        provider = FakeEmbeddingProvider()
        provider.embed = AsyncMock(return_value=[[0.1] * 16001, [0.2] * 16001])
        session = MagicMock()
        session.scalars = AsyncMock(return_value=[])

        with pytest.raises(EmbeddingProviderError, match="invalid"):
            await ensure_relation_embeddings(
                session, uuid4(), uuid4(), "a" * 64, _snapshot(), provider
            )

    asyncio.run(run())
