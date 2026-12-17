"""Tenant-scoped PostgreSQL cache for relation embeddings."""

import math
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy import cast, func
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.ext.asyncio import AsyncSession
from pgvector.sqlalchemy import VECTOR

from app.infrastructure.database.models import SchemaEmbedding
from app.providers.embeddings import EmbeddingProvider, EmbeddingProviderError
from app.providers.schema_discovery import SchemaSnapshot
from app.services.schema_retrieval import relation_document


def relation_key(schema_name: str | None, table_name: str) -> str:
    return f"{schema_name or ''}.{table_name}"


async def ensure_relation_embeddings(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
    schema_hash: str,
    snapshot: SchemaSnapshot,
    provider: EmbeddingProvider,
) -> None:
    """Embed and persist only relations not already present in the vector index."""
    model_name = getattr(provider, "model", None)
    if not isinstance(model_name, str) or not model_name.strip() or len(model_name) > 200:
        raise EmbeddingProviderError("Embedding model identity is invalid.")

    result = await session.scalars(
        select(SchemaEmbedding.relation_key).where(
            SchemaEmbedding.tenant_id == tenant_id,
            SchemaEmbedding.data_source_id == data_source_id,
            SchemaEmbedding.schema_hash == schema_hash,
            SchemaEmbedding.embedding_model == model_name,
        )
    )
    cached = set(result)
    missing = [
        relation
        for relation in snapshot.relations
        if relation_key(relation.schema, relation.name) not in cached
    ]

    if missing:
        vectors = await provider.embed([relation_document(relation) for relation in missing])
        if len(vectors) != len(missing):
            raise EmbeddingProviderError("Embedding response count did not match the schema.")
        values = []
        for relation, vector in zip(missing, vectors, strict=True):
            if (
                not vector
                or len(vector) > 16000
                or not all(math.isfinite(float(value)) for value in vector)
            ):
                raise EmbeddingProviderError("Embedding vector is invalid.")
            key = relation_key(relation.schema, relation.name)
            cached.add(key)
            values.append(
                {
                    "id": uuid4(),
                    "tenant_id": tenant_id,
                    "data_source_id": data_source_id,
                    "schema_hash": schema_hash,
                    "embedding_model": model_name,
                    "relation_key": key,
                    "embedding": [float(value) for value in vector],
                }
            )
        statement = postgresql_insert(SchemaEmbedding).values(values).on_conflict_do_nothing(
            constraint="uq_schema_embeddings_source_version_model_relation"
        )
        await session.execute(statement)


async def find_semantic_relation_scores(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
    schema_hash: str,
    embedding_model: str,
    query_embedding: list[float],
    max_results: int = 64,
) -> dict[str, float]:
    """Return nearest tenant-scoped relations using PostgreSQL's HNSW index."""
    if not query_embedding or len(query_embedding) > 16000:
        raise EmbeddingProviderError("Query embedding dimensions are unsupported.")
    if not all(math.isfinite(float(value)) for value in query_embedding):
        raise EmbeddingProviderError("Query embedding contains a non-finite value.")
    if not 1 <= max_results <= 500:
        raise ValueError("max_results must be between 1 and 500.")

    if len(query_embedding) == 768:
        indexed_embedding = cast(SchemaEmbedding.embedding, VECTOR(768))
        distance = indexed_embedding.cosine_distance(query_embedding)
        dimension_filter = func.vector_dims(SchemaEmbedding.embedding) == 768
    else:
        distance = SchemaEmbedding.embedding.cosine_distance(query_embedding)
        dimension_filter = None
    filters = [
        SchemaEmbedding.tenant_id == tenant_id,
        SchemaEmbedding.data_source_id == data_source_id,
        SchemaEmbedding.schema_hash == schema_hash,
        SchemaEmbedding.embedding_model == embedding_model,
    ]
    if dimension_filter is not None:
        filters.append(dimension_filter)
    result = await session.execute(
        select(SchemaEmbedding.relation_key, (1 - distance).label("similarity"))
        .where(*filters)
        .order_by(distance)
        .limit(max_results)
    )
    return {relation_key: float(score) for relation_key, score in result.all()}
