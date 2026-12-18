"""Tenant-scoped storage for versioned, row-free schema discovery results."""

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.models import DataSourceSchemaSnapshot
from app.providers.schema_discovery import (
    ColumnMetadata,
    ForeignKeyMetadata,
    IndexMetadata,
    RelationMetadata,
    SchemaSnapshot,
)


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


async def get_latest_schema_snapshot(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
) -> DataSourceSchemaSnapshot | None:
    """Load the newest persisted metadata for this tenant-owned source."""

    return await session.scalar(
        select(DataSourceSchemaSnapshot)
        .where(
            DataSourceSchemaSnapshot.tenant_id == tenant_id,
            DataSourceSchemaSnapshot.data_source_id == data_source_id,
        )
        .order_by(DataSourceSchemaSnapshot.discovered_at.desc())
        .limit(1)
    )


def schema_snapshot_from_dict(value: dict) -> SchemaSnapshot:
    """Rebuild a typed schema snapshot from its JSON database representation."""

    relations = tuple(
        RelationMetadata(
            schema=item.get("schema"),
            name=item["name"],
            kind=item["kind"],
            columns=tuple(ColumnMetadata(**column) for column in item["columns"]),
            primary_key=tuple(item["primary_key"]),
            foreign_keys=tuple(
                ForeignKeyMetadata(
                    columns=tuple(key["columns"]),
                    referred_schema=key.get("referred_schema"),
                    referred_table=key["referred_table"],
                    referred_columns=tuple(key["referred_columns"]),
                )
                for key in item["foreign_keys"]
            ),
            indexes=tuple(
                IndexMetadata(
                    name=index.get("name"),
                    columns=tuple(index["columns"]),
                    unique=index["unique"],
                )
                for index in item["indexes"]
            ),
        )
        for item in value["relations"]
    )
    return SchemaSnapshot(
        dialect=value["dialect"],
        schemas=tuple(value["schemas"]),
        relations=relations,
    )
