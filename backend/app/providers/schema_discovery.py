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
    if inspector.dialect.name == "mssql" and selected_schemas:
        catalog_relations = _discover_sqlserver_catalog(connection, selected_schemas)
        if catalog_relations:
            return SchemaSnapshot(
                dialect=inspector.dialect.name,
                schemas=tuple(selected_schemas),
                relations=tuple(catalog_relations),
            )

    sqlserver_columns: dict[tuple[str, str], list[tuple[str, str, bool, int | None]]] = {}
    if inspector.dialect.name == "mssql" and selected_schemas:
        # SQLAlchemy's generic SQL Server inspector can omit columns on some
        # driver/server combinations. Read complete, read-only column metadata
        # directly from catalogs; this also preserves CLR type names.
        type_statement = text(
            "SELECT s.name, o.name, c.name, t.name, c.is_nullable, pk.key_ordinal "
            "FROM sys.objects AS o "
            "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
            "JOIN sys.columns AS c ON c.object_id = o.object_id "
            "JOIN sys.types AS t ON t.user_type_id = c.user_type_id "
            "LEFT JOIN ("
            "SELECT i.object_id, ic.column_id, ic.key_ordinal "
            "FROM sys.indexes AS i "
            "JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "WHERE i.is_primary_key = 1"
            ") AS pk ON pk.object_id = c.object_id AND pk.column_id = c.column_id "
            "WHERE o.type IN ('U', 'V') AND s.name IN :schemas"
            " ORDER BY s.name, o.name, c.column_id"
        ).bindparams(bindparam("schemas", expanding=True))
        try:
            for row in connection.execute(
                type_statement, {"schemas": list(selected_schemas)}
            ):
                sqlserver_columns.setdefault((row[0], row[1]), []).append(
                    (row[2], row[3], bool(row[4]), row[5])
                )
        except Exception:
            # Preserve the portable inspector fallback if catalog visibility
            # is restricted; no database rows are read by this query.
            sqlserver_columns = {}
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
            catalog_columns = sqlserver_columns.get((schema or "", name), [])
            if catalog_columns:
                columns = tuple(
                    ColumnMetadata(
                        name=column_name,
                        data_type=data_type,
                        nullable=nullable,
                        primary_key_position=key_ordinal or pk_positions.get(column_name),
                    )
                    for column_name, data_type, nullable, key_ordinal in catalog_columns
                )
            else:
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


def _discover_sqlserver_catalog(
    connection: Connection,
    schemas: tuple[str, ...],
) -> list[RelationMetadata]:
    """Read SQL Server tables, views, columns, keys, and indexes in set queries."""
    schema_filter = bindparam("schemas", expanding=True)
    columns_statement = text(
        "SELECT s.name, o.name, o.type, c.name, t.name, c.is_nullable "
        "FROM sys.objects AS o "
        "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
        "LEFT JOIN sys.columns AS c ON c.object_id = o.object_id "
        "LEFT JOIN sys.types AS t ON t.user_type_id = c.user_type_id "
        "WHERE o.type IN ('U', 'V') AND s.name IN :schemas "
        "ORDER BY s.name, o.name, c.column_id"
    ).bindparams(schema_filter)
    try:
        column_rows = list(connection.execute(columns_statement, {"schemas": list(schemas)}))
    except Exception:
        return []
    if not column_rows:
        return []

    # Gather each relation's columns and ordered primary key metadata.
    relation_values: dict[tuple[str, str], dict[str, Any]] = {}
    for schema, table, object_type, name, data_type, nullable in column_rows:
        key = (schema, table)
        value = relation_values.setdefault(key, {"kind": "table" if object_type == "U" else "view", "columns": [], "primary_key": []})
        if name is not None:
            value["columns"].append(ColumnMetadata(
                name=name,
                data_type=str(data_type or "unknown"),
                nullable=bool(nullable),
                primary_key_position=None,
            ))

    foreign_keys: dict[tuple[str, str, str], dict[str, Any]] = {}
    foreign_key_statement = text(
        "SELECT ps.name, po.name, fk.name, rs.name, ro.name, pc.name, rc.name, fkc.constraint_column_id "
        "FROM sys.foreign_keys AS fk "
        "JOIN sys.objects AS po ON po.object_id = fk.parent_object_id "
        "JOIN sys.schemas AS ps ON ps.schema_id = po.schema_id "
        "JOIN sys.objects AS ro ON ro.object_id = fk.referenced_object_id "
        "JOIN sys.schemas AS rs ON rs.schema_id = ro.schema_id "
        "JOIN sys.foreign_key_columns AS fkc ON fkc.constraint_object_id = fk.object_id "
        "JOIN sys.columns AS pc ON pc.object_id = fkc.parent_object_id AND pc.column_id = fkc.parent_column_id "
        "JOIN sys.columns AS rc ON rc.object_id = fkc.referenced_object_id AND rc.column_id = fkc.referenced_column_id "
        "WHERE ps.name IN :schemas ORDER BY ps.name, po.name, fk.name, fkc.constraint_column_id"
    ).bindparams(bindparam("schemas", expanding=True))
    try:
        for pschema, ptable, fk_name, rschema, rtable, pcolumn, rcolumn, ordinal in connection.execute(
            foreign_key_statement, {"schemas": list(schemas)}
        ):
            key = (pschema, ptable, fk_name)
            item = foreign_keys.setdefault(key, {"schema": rschema, "table": rtable, "columns": [], "referred_columns": []})
            item["columns"].append((ordinal, pcolumn))
            item["referred_columns"].append((ordinal, rcolumn))
    except Exception:
        foreign_keys = {}

    indexes: dict[tuple[str, str, str], dict[str, Any]] = {}
    index_statement = text(
        "SELECT s.name, o.name, i.name, i.is_unique, i.is_primary_key, c.name, ic.key_ordinal "
        "FROM sys.indexes AS i "
        "JOIN sys.objects AS o ON o.object_id = i.object_id "
        "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
        "JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
        "JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
        "WHERE o.type IN ('U', 'V') AND s.name IN :schemas AND i.type > 0 "
        "AND i.is_hypothetical = 0 AND ic.key_ordinal > 0 "
        "ORDER BY s.name, o.name, i.name, ic.key_ordinal"
    ).bindparams(bindparam("schemas", expanding=True))
    try:
        primary_keys: dict[tuple[str, str], list[tuple[int, str]]] = {}
        for schema, table, index_name, unique, is_primary_key, column, ordinal in connection.execute(
            index_statement, {"schemas": list(schemas)}
        ):
            key = (schema, table, index_name)
            item = indexes.setdefault(key, {"unique": bool(unique), "columns": []})
            item["columns"].append((ordinal, column))
            if is_primary_key:
                primary_keys.setdefault((schema, table), []).append((ordinal, column))
    except Exception:
        indexes = {}
        primary_keys = {}

    result: list[RelationMetadata] = []
    for (schema, table), value in sorted(relation_values.items()):
        pk_positions = {column: ordinal for ordinal, column in primary_keys.get((schema, table), [])}
        value["columns"] = [
            ColumnMetadata(
                name=column.name,
                data_type=column.data_type,
                nullable=column.nullable,
                primary_key_position=pk_positions.get(column.name),
            )
            for column in value["columns"]
        ]
        table_foreign_keys = tuple(
            ForeignKeyMetadata(
                columns=tuple(column for _, column in sorted(item["columns"])),
                referred_schema=item["schema"],
                referred_table=item["table"],
                referred_columns=tuple(column for _, column in sorted(item["referred_columns"])),
            )
            for (fk_schema, fk_table, _), item in sorted(foreign_keys.items())
            if fk_schema == schema and fk_table == table
        )
        table_indexes = tuple(
            IndexMetadata(
                name=index_name,
                columns=tuple(column for _, column in sorted(item["columns"])),
                unique=item["unique"],
            )
            for (index_schema, index_table, index_name), item in sorted(indexes.items())
            if index_schema == schema and index_table == table
        )
        result.append(RelationMetadata(
            schema=schema,
            name=table,
            kind=value["kind"],
            columns=tuple(value["columns"]),
            primary_key=tuple(name for _, name in sorted(primary_keys.get((schema, table), []))),
            foreign_keys=table_foreign_keys,
            indexes=table_indexes,
        ))
    return result


async def discover_schema_async(
    connection: AsyncConnection,
    schemas: tuple[str, ...] | None = None,
) -> SchemaSnapshot:
    """Async-connection adapter for :func:`discover_schema`."""
    return await connection.run_sync(discover_schema, schemas)
