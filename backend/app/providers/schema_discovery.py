"""Read-only, dialect-neutral database schema discovery."""

from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True, slots=True)
class ColumnMetadata:
    name: str
    data_type: str
    nullable: bool
    primary_key_position: int | None


@dataclass(frozen=True, slots=True)
class ForeignKeyMetadata:
    columns: tuple[str, ...]
    referred_schema: str | None
    referred_table: str
    referred_columns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IndexMetadata:
    name: str | None
    columns: tuple[str, ...]
    unique: bool


@dataclass(frozen=True, slots=True)
class RelationMetadata:
    schema: str | None
    name: str
    kind: str
    columns: tuple[ColumnMetadata, ...]
    primary_key: tuple[str, ...]
    foreign_keys: tuple[ForeignKeyMetadata, ...]
    indexes: tuple[IndexMetadata, ...]


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    dialect: str
    schemas: tuple[str | None, ...]
    relations: tuple[RelationMetadata, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable metadata without database row contents."""
        return asdict(self)


def discover_schema(
    connection: Connection,
    schemas: tuple[str, ...] | None = None,
) -> SchemaSnapshot:
    """Inspect tables, views, keys, and indexes in explicitly selected schemas.

    By default, discovery is limited to the connection's default schema. This
    avoids inadvertently exposing catalog metadata from unrelated schemas.
    The function issues catalog inspection calls only; it never selects rows.
    """

    inspector = inspect(connection)
    selected_schemas = schemas or (inspector.default_schema_name,)
    relations: list[RelationMetadata] = []

    for schema in selected_schemas:
        table_names = set(inspector.get_table_names(schema=schema))
        view_names = set(inspector.get_view_names(schema=schema)) - table_names
        for name in sorted(table_names | view_names):
            pk_columns = tuple(
                inspector.get_pk_constraint(name, schema=schema).get("constrained_columns")
                or ()
            )
            pk_positions = {column: index + 1 for index, column in enumerate(pk_columns)}
            columns = tuple(
                ColumnMetadata(
                    name=column["name"],
                    data_type=str(column["type"]),
                    nullable=bool(column.get("nullable", True)),
                    primary_key_position=pk_positions.get(column["name"]),
                )
                for column in inspector.get_columns(name, schema=schema)
            )
            foreign_keys = tuple(
                ForeignKeyMetadata(
                    columns=tuple(foreign_key.get("constrained_columns") or ()),
                    referred_schema=foreign_key.get("referred_schema"),
                    referred_table=foreign_key["referred_table"],
                    referred_columns=tuple(foreign_key.get("referred_columns") or ()),
                )
                for foreign_key in inspector.get_foreign_keys(name, schema=schema)
            )
            indexes = tuple(
                IndexMetadata(
                    name=index.get("name"),
                    columns=tuple(index.get("column_names") or ()),
                    unique=bool(index.get("unique", False)),
                )
                for index in inspector.get_indexes(name, schema=schema)
                if index.get("column_names")
            )
            relations.append(
                RelationMetadata(
                    schema=schema,
                    name=name,
                    kind="table" if name in table_names else "view",
                    columns=columns,
                    primary_key=pk_columns,
                    foreign_keys=foreign_keys,
                    indexes=indexes,
                )
            )

    return SchemaSnapshot(
        dialect=inspector.dialect.name,
        schemas=tuple(selected_schemas),
        relations=tuple(relations),
    )


async def discover_schema_async(
    connection: AsyncConnection,
    schemas: tuple[str, ...] | None = None,
) -> SchemaSnapshot:
    """Async-connection adapter for :func:`discover_schema`."""
    return await connection.run_sync(discover_schema, schemas)
