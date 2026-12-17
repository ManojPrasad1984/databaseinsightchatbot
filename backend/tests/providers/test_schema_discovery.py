from sqlalchemy import create_engine, text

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
