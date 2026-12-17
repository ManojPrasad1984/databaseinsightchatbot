import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from app.infrastructure.database.base import Base
from app.infrastructure.database.models import Tenant, User
from app.infrastructure.database import session as _session_events  # noqa: F401


@pytest.fixture
def tenant_users():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[Tenant.__table__, User.__table__])
    tenants = [
        Tenant(name="Tenant One", slug="tenant-one"),
        Tenant(name="Tenant Two", slug="tenant-two"),
    ]
    with Session(engine) as session:
        session.add_all(tenants)
        session.commit()
        tenant_ids = [tenant.id for tenant in tenants]

    users = []
    for index, tenant_id in enumerate(tenant_ids, start=1):
        user = User(
            tenant_id=tenant_id,
            email=f"user{index}@example.test",
            display_name=f"User {index}",
            identity_provider="local",
            identity_subject=f"local-{index}",
            is_active=True,
        )
        with Session(engine, info={"tenant_id": tenant_id}) as session:
            session.add(user)
            session.commit()
            users.append(user.id)

    try:
        yield engine, tenant_ids, users
    finally:
        engine.dispose()


def test_orm_selects_are_filtered_to_authenticated_tenant(tenant_users):
    engine, tenant_ids, users = tenant_users

    with Session(engine, info={"tenant_id": tenant_ids[0]}) as session:
        found = session.scalars(select(User)).all()

    assert [user.id for user in found] == [users[0]]


def test_orm_writes_cannot_cross_tenant_or_run_without_context(tenant_users):
    engine, tenant_ids, users = tenant_users

    with Session(engine, info={"tenant_id": tenant_ids[0]}) as session:
        session.add(
            User(
                tenant_id=tenant_ids[1],
                email="intruder@example.test",
                display_name="Wrong tenant",
                identity_provider="local",
                identity_subject="intruder",
            )
        )
        with pytest.raises(PermissionError, match="outside the authenticated tenant"):
            session.flush()
        session.rollback()

    with Session(engine) as session:
        session.add(
            User(
                tenant_id=tenant_ids[0],
                email="missing-context@example.test",
                display_name="No context",
                identity_provider="local",
                identity_subject="missing-context",
            )
        )
        with pytest.raises(PermissionError, match="Tenant context is required"):
            session.flush()
        session.rollback()


def test_bulk_orm_updates_are_tenant_filtered(tenant_users):
    engine, tenant_ids, users = tenant_users

    with Session(engine, info={"tenant_id": tenant_ids[0]}) as session:
        session.execute(update(User).values(is_active=False))
        session.commit()

    with Session(engine) as session:
        active = session.scalars(select(User).order_by(User.email)).all()

    assert [user.is_active for user in active] == [False, True]
