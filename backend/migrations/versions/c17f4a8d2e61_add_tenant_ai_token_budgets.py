"""add tenant-scoped daily AI token budgets

Revision ID: c17f4a8d2e61
Revises: 2a6e1bd047c9
Create Date: 2026-12-18

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c17f4a8d2e61"
down_revision: Union[str, Sequence[str], None] = "2a6e1bd047c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "query_history",
        sa.Column("ai_tokens_used", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        "ck_query_history_ai_tokens",
        "query_history",
        "ai_tokens_used IS NULL OR ai_tokens_used >= 0",
    )
    op.create_table(
        "tenant_ai_token_usage",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("usage_date", sa.Date(), nullable=False),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False),
        sa.Column("used_tokens", sa.Integer(), nullable=False),
        sa.CheckConstraint("reserved_tokens >= 0", name="ck_tenant_ai_reserved_tokens"),
        sa.CheckConstraint("used_tokens >= 0", name="ck_tenant_ai_used_tokens"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"],
            name="fk_tenant_ai_token_usage_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "usage_date"),
    )
    op.execute("ALTER TABLE tenant_ai_token_usage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_ai_token_usage FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenant_ai_token_usage USING "
        "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid) WITH CHECK "
        "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_table("tenant_ai_token_usage")
    op.drop_constraint("ck_query_history_ai_tokens", "query_history", type_="check")
    op.drop_column("query_history", "ai_tokens_used")
