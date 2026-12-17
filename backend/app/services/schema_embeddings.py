"""Tenant-scoped PostgreSQL cache for relation embeddings."""

import math
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import SchemaEmbedding
from app.providers.embeddings import EmbeddingProvider, EmbeddingProviderError
from app.providers.schema_discovery import SchemaSnapshot
from app.services.schema_retrieval import relation_document


def relation_key(schema_name: str | None, table_name: str) -> str:
    return f"{schema_name or ''}.{table_name}"


async def get_or_create_relation_embeddings(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
    schema_hash: str,
    snapshot: SchemaSnapshot,
    provider: EmbeddingProvider,
) -> list[list[float]]:
    """Load cached vectors or embed and persist only relations not yet cached."""
    model_name = getattr(provider, "model", None)
    if not isinstance(model_name, str) or not model_name.strip() or len(model_name) > 200:
        raise EmbeddingProviderError("Embedding model identity is invalid.")

    result = await session.scalars(
        select(SchemaEmbedding).where(
            SchemaEmbedding.tenant_id == tenant_id,
            SchemaEmbedding.data_source_id == data_source_id,
            SchemaEmbedding.schema_hash == schema_hash,
            SchemaEmbedding.embedding_model == model_name,
        )
    )
    cached = {item.relation_key: item.embedding for item in result}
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
            if not vector or not all(math.isfinite(float(value)) for value in vector):
                raise EmbeddingProviderError("Embedding vector is invalid.")
            key = relation_key(relation.schema, relation.name)
            cached[key] = [float(value) for value in vector]
            values.append(
                {
                    "id": uuid4(),
                    "tenant_id": tenant_id,
                    "data_source_id": data_source_id,
                    "schema_hash": schema_hash,
                    "embedding_model": model_name,
                    "relation_key": key,
                    "embedding": cached[key],
                }
            )
        statement = postgresql_insert(SchemaEmbedding).values(values).on_conflict_do_nothing(
            constraint="uq_schema_embeddings_source_version_model_relation"
        )
        await session.execute(statement)

    return [
        cached[relation_key(relation.schema, relation.name)]
        for relation in snapshot.relations
    ]
