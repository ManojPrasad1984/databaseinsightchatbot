"""Read-only, dialect-neutral database schema discovery."""

from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import Connection, bindparam, inspect, text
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

    By default, SQL Server discovery includes schemas visible to the connected
    principal, excluding system schemas. Other dialects remain limited to the
    connection's default schema. The function inspects catalog metadata only;
    it never selects application rows.
    """

    inspector = inspect(connection)
    if schemas is not None:
        selected_schemas = schemas
    elif inspector.dialect.name == "mssql":
        visible_schemas = tuple(
            schema
            for schema in inspector.get_schema_names()
            if schema.casefold() not in {"sys", "information_schema"}
        )
        selected_schemas = visible_schemas or (inspector.default_schema_name,)
    else:
        selected_schemas = (inspector.default_schema_name,)
    sqlserver_types: dict[tuple[str, str, str], str] = {}
    if inspector.dialect.name == "mssql" and selected_schemas:
        # SQLAlchemy's generic inspector reports SQL Server CLR types such as
        # geography as NULL. Read only catalog metadata to recover exact names.
        type_statement = text(
            "SELECT s.name, o.name, c.name, t.name "
            "FROM sys.objects AS o "
            "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
            "JOIN sys.columns AS c ON c.object_id = o.object_id "
            "JOIN sys.types AS t ON t.user_type_id = c.user_type_id "
            "WHERE o.type IN ('U', 'V') AND s.name IN :schemas"
        ).bindparams(bindparam("schemas", expanding=True))
        try:
            for row in connection.execute(
                type_statement, {"schemas": list(selected_schemas)}
            ):
                sqlserver_types[(row[0], row[1], row[2])] = row[3]
        except Exception:
            # Preserve the portable inspector fallback if catalog visibility
            # is restricted; no database rows are read by this query.
            sqlserver_types = {}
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
                    data_type=sqlserver_types.get(
                        (schema or "", name, column["name"]), str(column["type"])
                    ),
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
