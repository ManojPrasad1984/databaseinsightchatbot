# Database Insight AI

Database Insight AI provides tenant-scoped, read-only natural-language analytics across PostgreSQL, SQL Server, MySQL, and Oracle data sources. It discovers schema metadata, retrieves relevant tables and columns, generates SQL through a configured AI provider, validates the SQL against the discovered schema, and returns bounded results in a React workspace.

## Local development

Requirements: Python 3.12, Node.js 22, `uv`, and optionally Docker Desktop.

1. Copy `.env.example` to `.env` and replace both PostgreSQL passwords with strong local-only values. Never commit `.env`.
2. Start the local platform database with `docker compose -f infrastructure/docker/docker-compose.yml up -d postgres`.
3. Install Python dependencies and apply additive migrations:

   ```powershell
   uv sync
   uv run alembic upgrade head
   uv run pytest -q
   ```

4. Start the API and frontend in separate terminals:

   ```powershell
   uv run uvicorn app.main:app --app-dir backend --reload
   ```

   ```powershell
   cd frontend
   npm ci
   npm run dev
   ```

The local API uses Ollama (`qwen2.5:3b`) for no-cost local chat and accepts a development user UUID only under the local profile. Install/start Ollama and run `ollama pull qwen2.5:3b`; Docker Compose connects to the host Ollama service at `host.docker.internal:11434`. Requests still require an active local user and tenant in the platform database. New users are not tenant administrators by default. After reviewing the target tenant and user IDs, a platform operator can grant one admin role with `uv run python scripts/set_tenant_admin.py --tenant-id <uuid> --user-id <uuid>`; add `--revoke` to remove it. This command only updates one active user matching both IDs.

Tenant admins can register a source from the workspace. The API tests the connection and discovers metadata before saving, and stores only a password environment-variable reference. The referenced secret must exist on the API host and must be included in that tenant's `DATA_SOURCE_SECRET_ALLOWLIST_TENANT_<32_HEX_TENANT_UUID>` setting. This tenant-specific allowlist prevents admins from pointing connections at another tenant's configured source password. Admins can soft-disable and reactivate sources; lifecycle changes and schema refreshes are written to the tenant-scoped audit log without recording connection credentials. Use a least-privilege database account.

In demo, staging, UAT, and production, outbound source connections also require an exact `host:port` entry in `DATA_SOURCE_ALLOWED_ENDPOINTS` (comma-separated). Local development skips this restriction for local databases. This prevents tenant admins from turning database connectors into arbitrary network access; production network egress rules should also restrict the API to approved database networks.

Unit tests cover all configured provider dialects without external services. For credential-backed read-only connection and metadata checks, see [source database integration testing](docs/source-database-integration-testing.md).

Schema retrieval defaults to local BM25 lexical matching. To enable optional semantic retrieval without a hosted service, run Ollama locally, install an embedding model such as `embeddinggemma`, and set `SCHEMA_EMBEDDING_PROVIDER=ollama` on the API process. If Ollama is unavailable or rejects an oversized schema request, the query workflow falls back to lexical retrieval. Only schema names, column names/types, and the question are sent to the local embedding endpoint; database rows are not used for retrieval.

## Full local container stack

The app profile builds the API and web images and starts them with the local PostgreSQL service. PostgreSQL creates a separate non-superuser runtime role on first initialization. Apply reviewed migrations with the admin role, then start the stack:

```powershell
docker compose -f infrastructure/docker/docker-compose.yml --profile migrate run --rm migrate
docker compose -f infrastructure/docker/docker-compose.yml --profile app up --build -d
```

The role initialization script runs only when PostgreSQL creates a new data directory. For an existing Compose volume, run it once against the running database before starting the API; this preserves the existing volume and its data:

```powershell
docker compose -f infrastructure/docker/docker-compose.yml exec postgres /docker-entrypoint-initdb.d/01-create-runtime-role.sh
```

Open `http://127.0.0.1:8080`. The API is also published locally on port 8000. Compose uses the named `database-insight-postgres-data` volume so the platform database persists across container restarts. Do not remove that volume if its contents need to be preserved.

## Configuration

Configuration profiles are in `config/`: `local`, `staging`, `uat`, and `production`. Stage and UAT inherit the production security baseline and set lower per-environment workload limits. `demo` remains available for compatibility. Set backend `APP_ENV` to the target profile; runtime secrets and endpoints come from the hosting environment. Build the frontend with the matching Vite mode (`npm run build -- --mode staging`, `uat`, or `production`) and set its public Entra application values there. The UI shows the active profile so operators can check which environment they are using. Local mode uses Ollama and development identity; the mock AI provider is reserved for tests. Deployed profiles require Entra and a non-mock AI provider. Application Insights OpenTelemetry is wired for demo and deployed profiles, requires `APPLICATIONINSIGHTS_CONNECTION_STRING`, samples 5% of traces by default, disables live metrics, and excludes SQLAlchemy instrumentation. Sending telemetry to an Azure resource can incur ingestion charges, so do not configure that connection string until its cost is approved. Cloud storage, distributed coordination, infrastructure provisioning, and vault integrations remain deployment gaps. See [Azure deployment preparation](docs/azure-deployment-preparation.md).

`POSTGRES_PASSWORD` secures the platform database. A data source's `secret_reference` names an environment variable containing its read-only database password. No source rows are copied into the platform database; schema snapshots retain metadata only.

## Checks

```powershell
uv run pytest -q
uv run alembic check
uv run python -m compileall -q backend/app
cd frontend
npm ci
npm test
npm run lint
npm run build
```

GitHub Actions runs the backend suite against an ephemeral PostgreSQL service and checks the frontend. Dockerfiles and Compose configuration are under `infrastructure/docker/`.

## Security boundaries

- Query endpoints resolve an active tenant user before reading tenant-owned sources.
- The API limits in-flight work per process and coordinates the configured global query slots across replicas with PostgreSQL transaction-scoped advisory locks; it returns HTTP 429 with `Retry-After` when capacity is full.
- SQL parsing rejects writes, multiple statements, unsafe constructs, and relations outside the discovered schema. It also blocks known file, network, lock, and session-mutation routines that could perform side effects from a `SELECT`; result size and execution time are bounded.
- A conservative router sends clear greetings/help/general questions directly to the LLM without opening a source connection. A request reaches schema discovery and SQL generation only when it has both a data action and a data subject (or explicitly names a database/table). Ambiguous requests stay in chat. Generated SQL is re-parsed, schema-allowlisted, read-only, row-capped, bounded by AST-node/join/subquery limits, rejects cartesian joins, and runs with database-driver timeouts against read-only credentials.
- Identical normalized questions are coalesced and cached for 15 seconds per user/source in each API process. Cache entries are tenant-isolated and bounded in size; cache hits skip source database access and model usage. This in-process cache does not coalesce across separate API replicas.
- Data source connections use read-only transactions where supported and always roll back after the query.
- API and web containers run as non-root users.
- Tenant isolation is enforced by ORM/session scoping and PostgreSQL row-level security. In demo, staging, UAT, and production, readiness verifies the API database role is neither a superuser nor a `BYPASSRLS` role; run migrations with a separate database owner role. Production secret-vault integration remains a deployment requirement.
- Query execution concurrency is globally bounded across API replicas by transaction-scoped PostgreSQL advisory locks. Query admission is capped per tenant per UTC minute (default 30), and cloud AI calls reserve against a cross-replica daily tenant budget (default 100,000 tokens, configurable with `limits.max_ai_tokens_per_tenant_per_day`). Provider-reported token usage is stored on query history; if usage metadata is missing, the full reservation is charged. This is a token ceiling, not a dollar budget, and does not apply to local or mock models.

## Production implementation boundaries

The app includes working adapters for PostgreSQL, SQL Server, MySQL, and Oracle; Entra token validation; mock/local/OpenAI-compatible/Azure OpenAI chat providers; schema discovery; schema-grounded retrieval and SQL validation; bounded read-only execution; sampled Application Insights instrumentation for requests; and a PostgreSQL-backed daily token ceiling for cloud AI requests. Optional Ollama embeddings are cached by tenant, source, schema version, and model in PostgreSQL `pgvector`; 768-dimensional embeddings use an HNSW cosine index, while other dimensions use exact vector ranking. Results are combined with lexical retrieval. Distributed caching/queueing, Azure infrastructure, and Key Vault integration remain unimplemented. Those capabilities need implementation and environment-specific verification before this should be treated as an enterprise production deployment. See [Azure deployment preparation](docs/azure-deployment-preparation.md) for deployment prerequisites.
