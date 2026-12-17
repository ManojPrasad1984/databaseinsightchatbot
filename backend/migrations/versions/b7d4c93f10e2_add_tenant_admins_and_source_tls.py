"""add tenant admin flag and datasource TLS mode

Revision ID: b7d4c93f10e2
Revises: a2a82eb75471
Create Date: 2026-12-07
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7d4c93f10e2"
down_revision: Union[str, Sequence[str], None] = "a2a82eb75471"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "is_tenant_admin",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "data_sources",
        sa.Column(
            "ssl_mode",
            sa.String(length=20),
            server_default="require",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_data_sources_ssl_mode",
        "data_sources",
        "ssl_mode IN ('disable', 'require', 'verify-full')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_data_sources_ssl_mode", "data_sources", type_="check")
    op.drop_column("data_sources", "ssl_mode")
    op.drop_column("users", "is_tenant_admin")
