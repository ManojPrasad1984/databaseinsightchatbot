"""Enforce tenant boundaries in PostgreSQL itself.

Revision ID: d28e61b9c742
Revises: b7d4c93f10e2
"""

from typing import Sequence, Union

from alembic import op


revision: str = "d28e61b9c742"
down_revision: Union[str, Sequence[str], None] = "b7d4c93f10e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TENANT_TABLES = (
    "users",
    "data_sources",
    "data_source_schema_snapshots",
    "conversations",
    "messages",
    "query_history",
    "audit_logs",
)


def upgrade() -> None:
    # Identity lookup is enabled only by the authentication dependency while
    # resolving a user. Every later statement is scoped to the chosen tenant.
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenants USING "
        "(id = NULLIF(current_setting('app.tenant_id', true), '')::uuid OR "
        "current_setting('app.identity_lookup', true) = 'on') WITH CHECK "
        "(id = NULLIF(current_setting('app.tenant_id', true), '')::uuid OR "
        "current_setting('app.identity_lookup', true) = 'on')"
    )
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING "
            "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid OR "
            "current_setting('app.identity_lookup', true) = 'on') "
            "WITH CHECK "
            "(tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid OR "
            "current_setting('app.identity_lookup', true) = 'on')"
        )


def downgrade() -> None:
    for table in reversed(TENANT_TABLES):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY tenant_isolation ON tenants")
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants DISABLE ROW LEVEL SECURITY")
