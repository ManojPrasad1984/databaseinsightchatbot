# Azure deployment preparation

This project is prepared for a later Azure deployment; this guide does not create resources or incur charges.

## Suggested layout

- Azure Container Apps for the API and static web container, deployed from the two Dockerfiles under `infrastructure/docker/`.
- Azure Database for PostgreSQL Flexible Server for the platform database, with private networking and TLS required.
- Microsoft Entra ID single-page application registration for the React client and a protected API registration for the delegated scope configured as `VITE_ENTRA_API_SCOPE`.
- Azure Key Vault references for platform database password and AI provider credentials. Never place secrets in image build arguments or frontend variables.
- Application Insights and Log Analytics only after the desired retention and cost limits are approved.

## Before deployment

1. Provision an Entra tenant and app registrations; set the frontend client ID and API scope.
2. Create the PostgreSQL database, allow the `vector` extension on Azure Database for PostgreSQL Flexible Server, and apply reviewed Alembic migrations with a schema owner role that can create the extension. Create tenant/user bootstrap records and grant the API a separate non-owner, non-superuser role without `BYPASSRLS`. PostgreSQL row-level security policies are installed by the migrations and require `app.tenant_id` to be set in each authenticated transaction.
3. Set `APP_ENV=production`, database host/port/name/user, password secret reference, AI provider endpoint/model/key reference, and the required `verify-full` TLS mode through the hosting platform's secret manager. The platform database certificate must chain to a trusted CA in the API image. Set `DATA_SOURCE_ALLOWED_ENDPOINTS` to the comma-separated, exact `host:port` values that source connectors may reach. Inject each tenant's approved source passwords as separate environment secrets and set `DATA_SOURCE_SECRET_ALLOWLIST_TENANT_<32_HEX_TENANT_UUID>` to that tenant's approved variable names. Apply matching network egress restrictions at the hosting layer.
4. Configure the API's issuer, audience, and accepted tenant IDs. Do not enable development identity or mock AI.
5. Configure private ingress/egress, HTTPS, CORS/origin policy, health probes, backups, restore testing, alerts, and resource budgets.
6. Build and scan immutable container images in CI, deploy to a non-production environment, verify migrations and tenant boundaries, then approve production rollout.

## Manual release workflow

`.github/workflows/deploy-azure.yml` is a manually triggered release workflow. It builds immutable API/web images, starts a preconfigured Container Apps migration job, updates the two Container Apps only after migrations succeed, and checks the web and API readiness endpoints. It does not create Azure resources or run on pushes.

Before enabling it, configure a protected GitHub Environment named `production` with required reviewers, then add environment variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP`, `ACR_NAME`, `API_CONTAINER_APP`, `WEB_CONTAINER_APP`, `MIGRATION_JOB`, `VITE_ENTRA_CLIENT_ID`, `VITE_ENTRA_API_SCOPE`, and `DATA_SOURCE_ALLOWED_ENDPOINTS` (the approved comma-separated `host:port` destinations for source databases). Configure a federated credential for GitHub OIDC, grant the workflow identity only the required ACR push and Container Apps update/job-start permissions, and give the API/web apps and migration job AcrPull access to the registry through managed identity. Configure the API runtime secrets and network access in Azure. The migration job must use the database owner credentials from Key Vault and run `alembic upgrade head`; the API Container App must use the restricted runtime database role. The API and web apps must share one Container Apps environment; configure API ingress as internal on port 8000 and web ingress as external on port 8080. The workflow points the Nginx web container at the API by its Container App name.

The workflow requires an existing Azure Container Registry, Container Apps environment, API/web apps, and manual migration job. Dispatching it publishes images and can incur Azure charges; this repository change does not dispatch it or provision resources.

## Current limits

Startup and readiness require platform-database TLS, Entra issuer and audience values, an explicit outbound source allowlist, usable Azure OpenAI/OpenAI credentials, an Application Insights connection string, and a PostgreSQL runtime role without superuser or `BYPASSRLS` privileges. Application Insights uses 5% trace sampling, disables live metrics and SQLAlchemy instrumentation, and does not store offline telemetry locally. Exporting telemetry to Azure can incur data ingestion charges; leave the connection string unset until its cost is approved. Query admission uses an atomic, tenant-scoped PostgreSQL counter limited to 30 requests per UTC minute by default; configure `limits.max_queries_per_tenant_per_minute` for the deployment. Cloud AI calls also reserve against a cross-replica daily tenant budget (default 100,000 tokens). Provider-reported usage is settled after completion; missing usage metadata consumes the full reservation. This limits tokens rather than dollars, and local or mock models do not use the budget. Optional local embeddings are stored as tenant/source/schema/model-scoped `pgvector` values. A partial HNSW index accelerates 768-dimensional embeddings; other vector dimensions use exact ranking. Azure Database for PostgreSQL requires `vector` to be allowlisted before the migration creates the extension. The production profile's Azure Blob, queue, and distributed cache provider settings are not yet connected to runtime implementations; Application Insights OpenTelemetry is connected but requires an approved connection string to export data. Infrastructure-as-code, Azure identity bootstrap, managed database provisioning, and Key Vault SDK integration are also not implemented. The deployment workflow expects those resources to exist, and Azure hosting must inject secrets through Key Vault references. The API image installs Microsoft ODBC Driver 18 for SQL Server; Oracle runs in python-oracledb Thin mode. Credential-backed SQL Server, MySQL, and Oracle checks remain endpoint-specific.
