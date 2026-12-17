"""add tenant query rate windows

Revision ID: 9b6710c4d12f
Revises: f4c2b1a8d730
Create Date: 2026-12-17

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "9b6710c4d12f"
down_revision: Union[str, Sequence[str], None] = "f4c2b1a8d730"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "tenant_query_rate_windows",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.CheckConstraint("request_count >= 1", name="ck_tenant_query_rate_count"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"],
            name="fk_tenant_query_rate_windows_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id"),
    )
    op.execute("ALTER TABLE tenant_query_rate_windows ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_query_rate_windows FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenant_query_rate_windows USING "
        "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid) WITH CHECK "
        "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_table("tenant_query_rate_windows")
