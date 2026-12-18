import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.providers.schema_discovery import (
    ColumnMetadata,
    RelationMetadata,
    SchemaSnapshot,
)
from app.services.schema_catalog import (
    persist_schema_snapshot,
    schema_fingerprint,
    schema_snapshot_from_dict,
)


def _snapshot():
    relation = RelationMetadata(
        schema="public",
        name="customers",
        kind="table",
        columns=(ColumnMetadata("id", "INTEGER", False, 1),),
        primary_key=("id",),
        foreign_keys=(),
        indexes=(),
    )
    return SchemaSnapshot("postgresql", ("public",), (relation,))


class FakeResult:
    def __init__(self, result):
        self.result = result

    def scalar_one_or_none(self):
        return self.result


def test_schema_fingerprint_is_stable_and_contains_no_rows():
    snapshot = _snapshot()

    assert schema_fingerprint(snapshot) == schema_fingerprint(snapshot)
    assert len(schema_fingerprint(snapshot)) == 64
    assert "rows" not in snapshot.to_dict()


def test_schema_snapshot_json_round_trip_preserves_qualified_relations():
    snapshot = _snapshot()
    restored = schema_snapshot_from_dict(snapshot.to_dict())

    assert restored == snapshot
    assert restored.relations[0].schema == "public"
    assert restored.relations[0].name == "customers"


def test_schema_snapshot_upsert_is_atomic_and_tenant_scoped():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        snapshot_id = uuid4()
        session = MagicMock()
        session.execute = AsyncMock(return_value=FakeResult(snapshot_id))
        session.scalar = AsyncMock()

        result_id = await persist_schema_snapshot(
            session,
            tenant_id,
            source_id,
            _snapshot(),
        )

        assert result_id == snapshot_id
        statement = session.execute.call_args.args[0]
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT ON CONSTRAINT uq_schema_snapshots_source_version DO NOTHING" in sql
        assert statement.compile(dialect=postgresql.dialect()).params["tenant_id"] == tenant_id
        session.scalar.assert_not_awaited()

    asyncio.run(run())


def test_concurrent_schema_insert_reuses_existing_tenant_version():
    async def run():
        tenant_id = uuid4()
        source_id = uuid4()
        snapshot_id = uuid4()
        session = MagicMock()
        session.execute = AsyncMock(return_value=FakeResult(None))
        session.scalar = AsyncMock(return_value=snapshot_id)

        result_id = await persist_schema_snapshot(session, tenant_id, source_id, _snapshot())

        assert result_id == snapshot_id
        query = str(session.scalar.await_args.args[0])
        assert "data_source_schema_snapshots.tenant_id" in query
        assert "data_source_schema_snapshots.data_source_id" in query

    asyncio.run(run())
