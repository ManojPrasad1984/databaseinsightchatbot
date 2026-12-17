"""Tenant-scoped storage for versioned, row-free schema discovery results."""

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import DataSourceSchemaSnapshot
from app.providers.schema_discovery import SchemaSnapshot


def schema_fingerprint(snapshot: SchemaSnapshot) -> str:
    """Return a stable SHA-256 fingerprint for discovered schema metadata."""

    canonical = json.dumps(
        snapshot.to_dict(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def persist_schema_snapshot(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
    snapshot: SchemaSnapshot,
) -> UUID:
    """Store metadata once per tenant/source/schema version, atomically."""

    fingerprint = schema_fingerprint(snapshot)
    snapshot_id = uuid4()
    statement = (
        postgresql_insert(DataSourceSchemaSnapshot)
        .values(
            id=snapshot_id,
            tenant_id=tenant_id,
            data_source_id=data_source_id,
            schema_hash=fingerprint,
            relation_count=len(snapshot.relations),
            schema_json=snapshot.to_dict(),
        )
        .on_conflict_do_nothing(constraint="uq_schema_snapshots_source_version")
        .returning(DataSourceSchemaSnapshot.id)
    )
    inserted_id = (await session.execute(statement)).scalar_one_or_none()
    if inserted_id is not None:
        return inserted_id

    existing_id = await session.scalar(
        select(DataSourceSchemaSnapshot.id).where(
            DataSourceSchemaSnapshot.tenant_id == tenant_id,
            DataSourceSchemaSnapshot.data_source_id == data_source_id,
            DataSourceSchemaSnapshot.schema_hash == fingerprint,
        )
    )
    if existing_id is None:
        raise RuntimeError("Schema snapshot could not be stored.")
    return existing_id


async def get_schema_snapshot(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
    snapshot_id: UUID,
) -> DataSourceSchemaSnapshot | None:
    """Load a snapshot only when its source and tenant both match."""

    return await session.scalar(
        select(DataSourceSchemaSnapshot).where(
            DataSourceSchemaSnapshot.id == snapshot_id,
            DataSourceSchemaSnapshot.tenant_id == tenant_id,
            DataSourceSchemaSnapshot.data_source_id == data_source_id,
        )
    )
