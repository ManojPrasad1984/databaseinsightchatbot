import pytest
from sqlglot import parse_one

from app.security.sql_validation import SQLValidationError, validate_read_query


@pytest.mark.parametrize(
    ("dialect", "query"),
    [
        ("postgresql", "SELECT id FROM customers"),
        ("sqlserver", "SELECT TOP 10 [id] FROM [dbo].[customers]"),
        ("mysql", "SELECT `id` FROM `customers`"),
        ("oracle", "SELECT id FROM customers"),
        ("postgresql", "WITH recent AS (SELECT id FROM events) SELECT id FROM recent"),
        ("mysql", "SELECT id FROM a UNION SELECT id FROM b"),
    ],
)
def test_read_queries_are_normalized_and_bounded(dialect, query):
    result = validate_read_query(query, dialect, max_rows=50)

    assert result.row_limit == 50
    assert (
        "LIMIT 50" in result.sql.upper()
        or "FETCH FIRST 50 ROWS ONLY" in result.sql.upper()
        or "TOP 10" in result.sql.upper()
    )
    assert parse_one(result.sql, read=result.dialect)


@pytest.mark.parametrize(
    ("dialect", "query"),
    [
        ("postgresql", "UPDATE customers SET name = 'x'"),
        ("postgresql", "DELETE FROM customers"),
        ("mysql", "INSERT INTO customers (id) VALUES (1)"),
        ("oracle", "CREATE TABLE x (id INT)"),
        ("sqlserver", "EXEC xp_cmdshell 'whoami'"),
        ("postgresql", "SELECT * INTO backup FROM customers"),
        ("postgresql", "SELECT * FROM customers FOR UPDATE"),
        ("postgresql", "SELECT pg_sleep(30)"),
        ("postgresql", "SELECT pg_notify('channel', 'payload')"),
        ("postgresql", "SELECT set_config('app.tenant_id', 'other', false)"),
        ("mysql", "SELECT SLEEP(30)"),
        ("mysql", "SELECT GET_LOCK('shared-resource', 1)"),
        ("oracle", "SELECT SYS.UTL_HTTP.REQUEST('https://example.invalid') FROM customers"),
        ("oracle", "SELECT UTL_INADDR.GET_HOST_ADDRESS('example.invalid') FROM customers"),
        ("sqlserver", "SELECT * FROM OPENROWSET(BULK 'C:\\secret.txt', SINGLE_CLOB) AS contents"),
        ("postgresql", "SELECT 1; DELETE FROM customers"),
    ],
)
def test_unsafe_queries_are_rejected(dialect, query):
    with pytest.raises(SQLValidationError):
        validate_read_query(query, dialect)


def test_excessively_long_query_is_rejected_before_parsing():
    with pytest.raises(SQLValidationError, match="maximum allowed length"):
        validate_read_query("SELECT 1 " + (" " * 65_536), "postgresql")


def test_existing_limit_is_clamped_to_application_limit():
    result = validate_read_query("SELECT id FROM customers LIMIT 9000", "postgresql", 100)

    assert "LIMIT 100" in result.sql.upper()


def test_existing_smaller_limit_is_preserved():
    result = validate_read_query("SELECT id FROM customers LIMIT 10", "postgresql", 100)

    assert "LIMIT 10" in result.sql.upper()


def test_sql_server_top_limit_is_clamped():
    result = validate_read_query("SELECT TOP 9000 [id] FROM [dbo].[customers]", "sqlserver", 100)

    assert "TOP 100" in result.sql.upper()


def test_sqlglot_tsql_alias_used_by_provider_adapters_is_supported():
    result = validate_read_query("SELECT TOP 10 [id] FROM [dbo].[customers]", "tsql", 100)

    assert result.dialect == "tsql"
    assert "TOP 10" in result.sql.upper()


@pytest.mark.parametrize("query", ["", "   ", "SELECT 1; SELECT 2"])
def test_empty_or_multiple_statements_are_rejected(query):
    with pytest.raises(SQLValidationError):
        validate_read_query(query, "postgresql")


def test_unknown_dialect_is_rejected():
    with pytest.raises(SQLValidationError, match="Unsupported SQL dialect"):
        validate_read_query("SELECT 1", "sqlite")


def test_non_positive_row_limit_is_rejected():
    with pytest.raises(ValueError, match="positive"):
        validate_read_query("SELECT 1", "postgresql", 0)


def test_allowed_relations_are_enforced_through_common_table_expressions():
    result = validate_read_query(
        "WITH recent AS (SELECT id FROM public.customers) SELECT id FROM recent",
        "postgresql",
        allowed_relations=(("customers", "public"),),
    )

    assert "FROM recent" in result.sql


@pytest.mark.parametrize(
    ("query", "allowed"),
    [
        ("SELECT id FROM payroll", (("customers", "public"),)),
        ("SELECT id FROM private.customers", (("customers", "public"),)),
        (
            "SELECT id FROM warehouse.dbo.customers",
            (("customers", "dbo"),),
        ),
        (
            "SELECT id FROM customers",
            (("customers", "public"), ("customers", "archive")),
        ),
    ],
)
def test_relations_outside_discovered_schema_are_rejected(query, allowed):
    dialect = "sqlserver" if "warehouse." in query else "postgresql"
    with pytest.raises(SQLValidationError):
        validate_read_query(query, dialect, allowed_relations=allowed)


def test_query_exceeding_configured_join_limit_is_rejected_before_execution():
    sql = (
        "SELECT c.id FROM customers c "
        "JOIN orders o ON o.customer_id = c.id "
        "JOIN products p ON p.id = o.product_id"
    )

    with pytest.raises(SQLValidationError, match="too many tables"):
        validate_read_query(sql, "postgresql", max_joins=1)


def test_cartesian_join_is_rejected():
    with pytest.raises(SQLValidationError, match="Cross joins are not allowed"):
        validate_read_query("SELECT c.id FROM customers c JOIN orders o", "postgresql")


def test_query_with_too_many_ast_nodes_is_rejected():
    expression = " AND ".join(f"id = {number}" for number in range(30))

    with pytest.raises(SQLValidationError, match="too complex"):
        validate_read_query(f"SELECT id FROM customers WHERE {expression}", "postgresql", max_ast_nodes=50)


@pytest.mark.parametrize(
    ("dialect", "query", "expected"),
    [
        ("oracle", "SELECT name FROM products ORDER BY price DESC FETCH FIRST 10 ROWS ONLY", "FETCH FIRST 10 ROWS ONLY"),
        ("sqlserver", "SELECT name FROM products ORDER BY price DESC OFFSET 0 ROWS FETCH NEXT 10 ROWS ONLY", "FETCH NEXT 10 ROWS ONLY"),
        ("postgresql", "SELECT name FROM products ORDER BY price DESC FETCH FIRST 10 ROWS ONLY", "FETCH FIRST 10 ROWS ONLY"),
        ("oracle", "SELECT name FROM products ORDER BY price DESC FETCH FIRST 9000 ROWS ONLY", "FETCH FIRST 100 ROWS ONLY"),
        ("sqlserver", "SELECT name FROM products ORDER BY price OFFSET 20 ROWS FETCH NEXT 9000 ROWS ONLY", "OFFSET 20 ROWS FETCH NEXT 100 ROWS ONLY"),
        ("oracle", "SELECT name FROM products ORDER BY price FETCH FIRST ROW ONLY", "FETCH FIRST 1 ROWS ONLY"),
    ],
)
def test_standard_fetch_limits_are_accepted_and_clamped(dialect, query, expected):
    result = validate_read_query(query, dialect, 100)

    assert expected in result.sql.upper()


@pytest.mark.parametrize(
    "query",
    [
        "SELECT name FROM products FETCH FIRST 10 PERCENT ROWS ONLY",
        "SELECT name FROM products ORDER BY price FETCH FIRST 5 ROWS WITH TIES",
    ],
)
def test_fetch_that_can_exceed_the_row_cap_is_rejected(query):
    with pytest.raises(SQLValidationError):
        validate_read_query(query, "oracle", 100)


def test_recursive_cte_is_rejected():
    sql = (
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) "
        "SELECT x FROM n"
    )
    with pytest.raises(SQLValidationError, match="Recursive"):
        validate_read_query(sql, "postgresql")


def test_sql_server_style_recursive_cte_is_rejected():
    sql = (
        "WITH n (x) AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM n WHERE x < 5) "
        "SELECT x FROM n"
    )
    with pytest.raises(SQLValidationError, match="Recursive"):
        validate_read_query(sql, "sqlserver")


def test_ctes_count_toward_the_subquery_limit():
    sql = (
        "WITH a AS (SELECT id FROM customers), b AS (SELECT id FROM a) "
        "SELECT id FROM b"
    )
    with pytest.raises(SQLValidationError, match="subqueries"):
        validate_read_query(sql, "postgresql", max_subqueries=1)


def test_long_union_chain_is_rejected():
    sql = " UNION ALL ".join(f"SELECT {n} AS y FROM customers" for n in range(9))
    with pytest.raises(SQLValidationError, match="UNION"):
        validate_read_query(sql, "postgresql", max_ast_nodes=1000)


@pytest.mark.parametrize(
    ("dialect", "query"),
    [
        ("postgresql", "SELECT query_to_xml('SELECT * FROM secrets', true, false, '') FROM customers"),
        ("oracle", "SELECT DBMS_XMLGEN.GETXML('SELECT * FROM secrets') FROM customers"),
        ("postgresql", "SELECT pg_sleep_for('1 hour') FROM customers"),
    ],
)
def test_functions_that_run_hidden_queries_or_wait_are_rejected(dialect, query):
    with pytest.raises(SQLValidationError, match="prohibited"):
        validate_read_query(query, dialect)
