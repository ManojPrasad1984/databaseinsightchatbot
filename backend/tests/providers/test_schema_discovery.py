from sqlalchemy import create_engine, text
from types import SimpleNamespace
from unittest.mock import patch

from app.providers.schema_discovery import discover_schema


def test_discovery_returns_metadata_only_for_default_schema():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE departments (id INTEGER PRIMARY KEY)"))
            connection.execute(
                text(
                    "CREATE TABLE employees ("
                    "id INTEGER PRIMARY KEY, department_id INTEGER NOT NULL, "
                    "FOREIGN KEY (department_id) REFERENCES departments(id))"
                )
            )
            connection.execute(text("CREATE INDEX ix_employees_department ON employees(department_id)"))
            connection.execute(text("CREATE VIEW employee_ids AS SELECT id FROM employees"))
            connection.execute(text("INSERT INTO departments (id) VALUES (11)"))

            snapshot = discover_schema(connection)

        assert snapshot.dialect == "sqlite"
        assert {relation.name for relation in snapshot.relations} == {
            "departments",
            "employees",
            "employee_ids",
        }
        employee = next(item for item in snapshot.relations if item.name == "employees")
        assert employee.kind == "table"
        assert employee.primary_key == ("id",)
        assert employee.foreign_keys[0].referred_table == "departments"
        assert employee.indexes[0].columns == ("department_id",)
        assert all(column.primary_key_position is None for column in next(
            item for item in snapshot.relations if item.name == "employee_ids"
        ).columns)
        assert snapshot.to_dict()["relations"]
    finally:
        engine.dispose()


def test_discovery_can_select_an_explicit_schema():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE visible_table (id INTEGER PRIMARY KEY)"))
            connection.execute(text("ATTACH DATABASE ':memory:' AS other"))
            connection.execute(text("CREATE TABLE other.other_table (id INTEGER PRIMARY KEY)"))

            snapshot = discover_schema(connection, schemas=("other",))

        assert {relation.name for relation in snapshot.relations} == {
            "other_table",
        }
    finally:
        engine.dispose()


def test_sql_server_discovery_includes_visible_user_schemas_and_skips_system_schemas():
    class FakeInspector:
        dialect = SimpleNamespace(name="mssql")
        default_schema_name = "dbo"

        def get_schema_names(self):
            return ["dbo", "Person", "sys", "INFORMATION_SCHEMA"]

        def get_table_names(self, schema=None):
            return {"dbo": ["AWBuildVersion"], "Person": ["Address"]}.get(schema, [])

        def get_view_names(self, schema=None):
            return []

        def get_pk_constraint(self, name, schema=None):
            return {"constrained_columns": ["AddressID"] if name == "Address" else []}

        def get_columns(self, name, schema=None):
            column_name = "AddressID" if name == "Address" else "SystemInformationID"
            return [{"name": column_name, "type": "INTEGER", "nullable": False}]

        def get_foreign_keys(self, name, schema=None):
            return []

        def get_indexes(self, name, schema=None):
            return []

    with patch("app.providers.schema_discovery.inspect", return_value=FakeInspector()):
        snapshot = discover_schema(object())

    assert snapshot.schemas == ("dbo", "Person")
    assert {(relation.schema, relation.name) for relation in snapshot.relations} == {
        ("dbo", "AWBuildVersion"),
        ("Person", "Address"),
    }


def test_sql_server_discovery_recovers_clr_column_types_from_catalog_metadata():
    class FakeInspector:
        dialect = SimpleNamespace(name="mssql")
        default_schema_name = "dbo"

        def get_schema_names(self):
            return ["Person"]

        def get_table_names(self, schema=None):
            return ["Address"]

        def get_view_names(self, schema=None):
            return []

        def get_pk_constraint(self, name, schema=None):
            return {"constrained_columns": ["AddressID"]}

        def get_columns(self, name, schema=None):
            return [
                {"name": "AddressID", "type": "INTEGER", "nullable": False},
                {"name": "SpatialLocation", "type": "NULL", "nullable": True},
            ]

        def get_foreign_keys(self, name, schema=None):
            return []

        def get_indexes(self, name, schema=None):
            return []

    class FakeResult:
        def __iter__(self):
            return iter([("Person", "Address", "SpatialLocation", "geography")])

    class FakeConnection:
        def execute(self, statement, params):
            assert "sys.types" in str(statement)
            assert params == {"schemas": ["Person"]}
            return FakeResult()

    with patch("app.providers.schema_discovery.inspect", return_value=FakeInspector()):
        snapshot = discover_schema(FakeConnection())

    address = snapshot.relations[0]
    spatial = next(column for column in address.columns if column.name == "SpatialLocation")
    assert spatial.data_type == "geography"
