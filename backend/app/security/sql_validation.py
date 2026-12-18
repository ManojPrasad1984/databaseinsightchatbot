"""Dialect-aware validation for SQL intended for read-only data sources.

This gate is defense in depth. Data source credentials must still be read-only,
and callers must enforce tenant access before selecting a data source.
"""

from collections.abc import Iterable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SQLValidationError(ValueError):
    """Raised when SQL is not safe to execute as a bounded read query."""


_DIALECTS = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "sqlserver": "tsql",
    "mssql": "tsql",
    "tsql": "tsql",
    "mysql": "mysql",
    "oracle": "oracle",
}
_MAX_SQL_LENGTH = 65_536

_FORBIDDEN_EXPRESSIONS = (
    exp.Into,
    exp.Lock,
    exp.Command,
    exp.Transaction,
    exp.DDL,
    exp.DML,
    exp.Copy,
    exp.Pragma,
    exp.Attach,
    exp.Use,
)

# These functions can read server files, invoke external processes, or cause
# expensive waits even when nested inside an otherwise valid SELECT.
_FORBIDDEN_FUNCTIONS = {
    "BENCHMARK",
    "DBMS_LOCK.SLEEP",
    "DBMS_PIPE.RECEIVE_MESSAGE",
    # Oracle network packages and methods are parsed as anonymous SQL
    # functions (for example, SYS.UTL_HTTP.REQUEST becomes REQUEST). A SELECT
    # statement can therefore still perform outbound network activity.
    "GETADDRINFO",
    "GET_HOST_ADDRESS",
    "GET_HOST_NAME",
    "GETNAMEINFO",
    "HTTPURITYPE",
    "OPEN_CONNECTION",
    "REQUEST",
    "SEND_REQUEST",
    "UTL_HTTP",
    "LOAD_FILE",
    # SQL Server external data access functions can read files or contact
    # another server while appearing in a SELECT expression.
    "OPENQUERY",
    "OPENROWSET",
    "OPENDATASOURCE",
    # PostgreSQL advisory locks, session mutation, and notifications have
    # side effects despite being callable from SELECT.
    "PG_ADVISORY_LOCK",
    "PG_ADVISORY_XACT_LOCK",
    "PG_ADVISORY_XACT_LOCK_SHARED",
    "PG_ADVISORY_LOCK_SHARED",
    "PG_NOTIFY",
    "PG_CANCEL_BACKEND",
    "PG_TERMINATE_BACKEND",
    "SET_CONFIG",
    "PG_READ_BINARY_FILE",
    "PG_READ_FILE",
    "PG_SLEEP",
    # MySQL named locks mutate shared server state.
    "GET_LOCK",
    "RELEASE_LOCK",
    "RELEASE_ALL_LOCKS",
    "SLEEP",
    "XP_CMDSHELL",
    "PG_SLEEP_FOR",
    "PG_SLEEP_UNTIL",
    # Functions that run a query held in a string would bypass the relation
    # allowlist, because the inner query is never parsed or checked here.
    "QUERY_TO_XML",
    "QUERY_TO_XML_AND_XMLSCHEMA",
    "QUERY_TO_XMLSCHEMA",
    "CURSOR_TO_XML",
    "TABLE_TO_XML",
    "SCHEMA_TO_XML",
    "DATABASE_TO_XML",
    "GETXML",
    "GETXMLTYPE",
    "NEWCONTEXT",
    "DBLINK",
    "DBLINK_EXEC",
    # Server file and large-object access.
    "PG_LS_DIR",
    "PG_STAT_FILE",
    "LO_IMPORT",
    "LO_EXPORT",
    "LO_GET",
}
# A UNION/INTERSECT/EXCEPT chain longer than this is almost always a
# generated query gone wrong (for example, one branch per year or category).
_MAX_SET_OPERATIONS = 6


@dataclass(frozen=True, slots=True)
class ValidatedQuery:
    """A normalized, bounded query and the dialect it was parsed for."""

    sql: str
    dialect: str
    row_limit: int


def validate_read_query(
    sql: str,
    dialect: str,
    max_rows: int = 1000,
    allowed_relations: Iterable[tuple[str, str | None]] | None = None,
    max_ast_nodes: int = 400,
    max_joins: int = 4,
    max_subqueries: int = 3,
) -> ValidatedQuery:
    """Accept exactly one safe SELECT and apply a maximum result row count."""

    if not isinstance(sql, str) or not sql.strip():
        raise SQLValidationError("SQL query must not be empty.")
    if len(sql) > _MAX_SQL_LENGTH:
        raise SQLValidationError("SQL query exceeds the maximum allowed length.")
    if max_rows < 1:
        raise ValueError("max_rows must be a positive integer.")
    if min(max_ast_nodes, max_joins, max_subqueries) < 0:
        raise ValueError("SQL complexity limits cannot be negative.")

    normalized_dialect = _DIALECTS.get(dialect.strip().lower())
    if normalized_dialect is None:
        raise SQLValidationError("Unsupported SQL dialect.")

    try:
        statements = sqlglot.parse(sql, read=normalized_dialect)
    except ParseError as exc:
        raise SQLValidationError("SQL query could not be parsed.") from exc

    if len(statements) != 1 or statements[0] is None:
        raise SQLValidationError("Exactly one SQL statement is allowed.")

    statement = statements[0]
    if not isinstance(statement, (exp.Select, exp.SetOperation)):
        raise SQLValidationError("Only SELECT queries are allowed.")

    nodes = list(statement.walk())
    joins = list(statement.find_all(exp.Join))
    # CTEs are named subqueries, so they share the subquery budget.
    subqueries = list(statement.find_all(exp.Subquery)) + list(statement.find_all(exp.CTE))
    if len(nodes) > max_ast_nodes:
        raise SQLValidationError(
            "The query is too complex (too many expressions). Ask a narrower question."
        )
    if len(joins) > max_joins:
        raise SQLValidationError(
            f"The query joins too many tables (limit {max_joins}). Ask about fewer related tables."
        )
    if len(subqueries) > max_subqueries:
        raise SQLValidationError(
            f"The query nests too many subqueries (limit {max_subqueries}). Ask a simpler question."
        )
    # SQL Server and Oracle write recursive CTEs without RECURSIVE, so also
    # reject any CTE that reads from itself.
    for with_clause in statement.find_all(exp.With):
        if with_clause.args.get("recursive"):
            raise SQLValidationError("Recursive queries are not allowed.")
    for cte in statement.find_all(exp.CTE):
        cte_name = cte.alias_or_name.casefold()
        if cte_name and any(
            table.name.casefold() == cte_name and not table.db
            for table in cte.this.find_all(exp.Table)
        ):
            raise SQLValidationError("Recursive queries are not allowed.")
    if len(list(statement.find_all(exp.SetOperation))) > _MAX_SET_OPERATIONS:
        raise SQLValidationError("The query combines too many result sets with UNION.")
    for join in joins:
        if str(join.args.get("kind", "")).upper() == "CROSS":
            raise SQLValidationError("Cross joins are not allowed.")
        if not join.args.get("on") and not join.args.get("using"):
            raise SQLValidationError("Joins must include a matching condition.")

    for node in statement.walk():
        if isinstance(node, _FORBIDDEN_EXPRESSIONS):
            raise SQLValidationError("The query contains a prohibited operation.")
        if isinstance(node, exp.Func):
            function_name = node.sql_name().upper()
            if function_name in _FORBIDDEN_FUNCTIONS:
                raise SQLValidationError("The query contains a prohibited function.")
        if isinstance(node, exp.Anonymous) and node.name.upper() in _FORBIDDEN_FUNCTIONS:
            raise SQLValidationError("The query contains a prohibited function.")

    if allowed_relations is not None:
        allowed_by_name: dict[str, set[str | None]] = {}
        for relation_name, relation_schema in allowed_relations:
            allowed_by_name.setdefault(relation_name.casefold(), set()).add(
                relation_schema.casefold() if relation_schema else None
            )
        cte_names = {
            cte.alias_or_name.casefold()
            for cte in statement.find_all(exp.CTE)
            if cte.alias_or_name
        }
        for table in statement.find_all(exp.Table):
            name = table.name.casefold()
            if name in cte_names:
                continue
            if table.catalog:
                raise SQLValidationError("Cross-database references are not allowed.")
            schemas = allowed_by_name.get(name)
            if not schemas:
                raise SQLValidationError("The query references a relation outside the discovered schema.")
            requested_schema = table.db.casefold() if table.db else None
            if requested_schema is not None and requested_schema not in schemas:
                raise SQLValidationError("The query references a relation outside the discovered schema.")
            if requested_schema is None and len(schemas) > 1:
                raise SQLValidationError("The query references an ambiguous relation name.")

    # A generated query may request fewer rows, but a larger existing limit
    # must not override the application-level cap.
    existing_limit = statement.args.get("limit")
    if isinstance(existing_limit, exp.Fetch):
        # Standard FETCH FIRST/NEXT n ROWS ONLY (Oracle, SQL Server OFFSET ...
        # FETCH, PostgreSQL). PERCENT and WITH TIES can return more than n rows.
        options = existing_limit.args.get("limit_options")
        if options is not None and (
            options.args.get("percent") or options.args.get("with_ties")
        ):
            raise SQLValidationError(
                "FETCH with PERCENT or WITH TIES is not allowed; use a fixed row count."
            )
        count = existing_limit.args.get("count")
        if count is None:
            requested_rows = 1
        elif isinstance(count, exp.Literal) and count.is_int and int(count.this) > 0:
            requested_rows = int(count.this)
        else:
            raise SQLValidationError("Query limit must be a positive integer literal.")
        capped = existing_limit.copy()
        capped.set("count", exp.Literal.number(min(requested_rows, max_rows)))
        statement.set("limit", capped)
    elif existing_limit is not None:
        limit_value = existing_limit.expression
        if isinstance(limit_value, exp.Literal) and limit_value.is_int:
            statement.set(
                "limit",
                exp.Limit(
                    expression=exp.Literal.number(
                        min(int(limit_value.this), max_rows)
                    )
                ),
            )
        else:
            raise SQLValidationError("Query limit must be a positive integer literal.")
    else:
        statement = statement.limit(max_rows, copy=False)

    return ValidatedQuery(
        sql=statement.sql(dialect=normalized_dialect),
        dialect=normalized_dialect,
        row_limit=max_rows,
    )
