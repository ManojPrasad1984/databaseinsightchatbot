"""store schema embeddings as indexed pgvector values

Revision ID: 2a6e1bd047c9
Revises: 9b6710c4d12f
Create Date: 2026-12-17

"""

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import VECTOR
import sqlalchemy as sa


revision: str = "2a6e1bd047c9"
down_revision: Union[str, Sequence[str], None] = "9b6710c4d12f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.drop_constraint("ck_schema_embeddings_array", "schema_embeddings", type_="check")
    op.alter_column(
        "schema_embeddings",
        "embedding",
        existing_type=sa.JSON(),
        type_=VECTOR(),
        existing_nullable=False,
        postgresql_using="embedding::text::vector",
    )
    # The default local embedding model emits 768 values. A partial expression
    # index handles that model while preserving the generic vector column for
    # other dimensions (which use PostgreSQL's exact distance calculation).
    op.execute(
        "CREATE INDEX ix_schema_embeddings_embedding_hnsw ON schema_embeddings "
        "USING hnsw ((embedding::vector(768)) vector_cosine_ops) "
        "WITH (m = 16, ef_construction = 64) WHERE vector_dims(embedding) = 768"
    )


def downgrade() -> None:
    op.drop_index("ix_schema_embeddings_embedding_hnsw", table_name="schema_embeddings")
    op.alter_column(
        "schema_embeddings",
        "embedding",
        existing_type=VECTOR(),
        type_=sa.JSON(),
        existing_nullable=False,
        postgresql_using="embedding::text::json",
    )
    op.create_check_constraint(
        "ck_schema_embeddings_array",
        "schema_embeddings",
        "jsonb_typeof(embedding::jsonb) = 'array'",
    )
