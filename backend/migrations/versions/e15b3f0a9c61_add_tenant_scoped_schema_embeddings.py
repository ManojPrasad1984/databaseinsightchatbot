"""cache tenant-scoped relation embeddings for schema retrieval

Revision ID: e15b3f0a9c61
Revises: d28e61b9c742
Create Date: 2026-12-17

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e15b3f0a9c61"
down_revision: Union[str, Sequence[str], None] = "d28e61b9c742"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "schema_embeddings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("data_source_id", sa.Uuid(), nullable=False),
        sa.Column("schema_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding_model", sa.String(length=200), nullable=False),
        sa.Column("relation_key", sa.String(length=512), nullable=False),
        sa.Column("embedding", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(embedding::jsonb) = 'array'",
            name="ck_schema_embeddings_array",
        ),
        sa.ForeignKeyConstraint(
            ["data_source_id", "tenant_id"],
            ["data_sources.id", "data_sources.tenant_id"],
            name="fk_schema_embeddings_source_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "data_source_id",
            "tenant_id",
            "schema_hash",
            "embedding_model",
            "relation_key",
            name="uq_schema_embeddings_source_version_model_relation",
        ),
    )
    op.create_index(
        "ix_schema_embeddings_tenant_source_version",
        "schema_embeddings",
        ["tenant_id", "data_source_id", "schema_hash", "embedding_model"],
    )
    op.execute("ALTER TABLE schema_embeddings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE schema_embeddings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON schema_embeddings USING "
        "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid OR "
        "current_setting('app.identity_lookup', true) = 'on') WITH CHECK "
        "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid OR "
        "current_setting('app.identity_lookup', true) = 'on')"
    )


def downgrade() -> None:
    op.drop_table("schema_embeddings")
