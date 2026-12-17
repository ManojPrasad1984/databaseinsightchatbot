# Source database integration checks

The connector unit tests run without external services. For credential-backed checks, use the separate read-only smoke suite:

```powershell
uv run pytest -q backend/tests/integration/source_database_smoke.py
```

The suite runs a bounded `SELECT 1` in a read-only transaction where the provider supports it, then reads catalog metadata only. It does not select business rows or perform writes. Configure any database types you want to check with these environment variables:

| Database | Prefix |
| --- | --- |
| PostgreSQL | `DATABASE_INSIGHT_INTEGRATION_POSTGRESQL_` |
| SQL Server | `DATABASE_INSIGHT_INTEGRATION_SQLSERVER_` |
| MySQL | `DATABASE_INSIGHT_INTEGRATION_MYSQL_` |
| Oracle | `DATABASE_INSIGHT_INTEGRATION_ORACLE_` |

For each configured prefix, provide `HOST`, `NAME`, `USERNAME`, and `PASSWORD_ENV`. Set the variable named by `PASSWORD_ENV` to the connection password, and optionally set `PORT` and `SSL_MODE`. Only the environment variable name is read from the prefixed settings; the password is resolved in memory and is never printed by the test. Keep the test login read-only. SQL Server checks also require ODBC Driver 18; Oracle runs with python-oracledb Thin mode.

When no endpoint values are configured for a database type, its check is skipped. The standard unit test run does not collect this file.
