"""add user-scoped query history fields

Revision ID: f4c2b1a8d730
Revises: e15b3f0a9c61
Create Date: 2026-12-17

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f4c2b1a8d730"
down_revision: Union[str, Sequence[str], None] = "e15b3f0a9c61"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("query_history", sa.Column("user_id", sa.Uuid(), nullable=True))
    op.add_column("query_history", sa.Column("question", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_query_history_user_tenant",
        "query_history",
        "users",
        ["user_id", "tenant_id"],
        ["id", "tenant_id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_query_history_tenant_user_created",
        "query_history",
        ["tenant_id", "user_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_query_history_tenant_user_created", table_name="query_history")
    op.drop_constraint("fk_query_history_user_tenant", "query_history", type_="foreignkey")
    op.drop_column("query_history", "question")
    op.drop_column("query_history", "user_id")
