from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppConfig(StrictModel):
    name: str = "Database Insight AI"
    version: str = "0.1.0"
    debug: bool = False


class ApiConfig(StrictModel):
    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    prefix: str = "/api/v1"


class DatabaseConfig(StrictModel):
    platform: Literal["postgresql", "sqlserver", "mysql", "oracle"]
    driver: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    name: str | None = None
    username: str | None = None
    password: SecretStr | None = None
    password_env: str | None = None
    ssl_mode: Literal["disable", "require", "verify-full"] | None = None
    pool_size: int = Field(default=5, ge=1, le=100)
    max_overflow: int = Field(default=5, ge=0, le=100)
    pool_timeout_seconds: int = Field(default=30, ge=1)
    query_timeout_seconds: int = Field(default=30, ge=1)


class AIConfig(StrictModel):
    provider: Literal["mock", "ollama", "azure_openai", "openai"]
    model: str
    endpoint: str | None = None
    api_key: SecretStr | None = None
    api_key_env: str | None = None
    api_version: str | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2000, ge=1)
    request_timeout_seconds: int = Field(default=60, ge=1)


class SearchConfig(StrictModel):
    provider: Literal["postgresql", "azure_ai_search"]
    vector_enabled: bool = True
    embedding_provider: Literal["lexical", "ollama", "openai"] = "lexical"
    embedding_model: str = "embeddinggemma"
    embedding_dimensions: int = Field(default=768, ge=1, le=16000)
    embedding_endpoint: str = "http://127.0.0.1:11434"
    embedding_timeout_seconds: int = Field(default=20, ge=1, le=120)


class CacheConfig(StrictModel):
    provider: Literal["memory", "redis"]


class QueueConfig(StrictModel):
    provider: Literal["local", "postgresql", "azure_storage", "azure_service_bus"]


class StorageConfig(StrictModel):
    provider: Literal["local", "azure_blob"]
    local_path: str | None = None
    connection_string: SecretStr | None = None


class IdentityConfig(StrictModel):
    provider: Literal["development", "entra"]
    tenant_id_env: str = "ENTRA_DIRECTORY_TENANT_ID"
    audience_env: str = "ENTRA_API_AUDIENCE"
    required_scope: str = "databaseinsight.read"


class TelemetryConfig(StrictModel):
    provider: Literal["console", "application_insights"]
    enabled: bool = True
    connection_string: SecretStr | None = None
    sampling_ratio: float = Field(default=0.05, ge=0.0, le=1.0)


class SecurityConfig(StrictModel):
    enforce_read_only_queries: bool = True
    require_sql_validation: bool = True
    allow_mock_ai: bool = True
    allow_development_identity: bool = True
    allowed_source_endpoints: list[str] = Field(default_factory=list)
    max_sql_ast_nodes: int = Field(default=400, ge=50, le=2000)
    max_sql_joins: int = Field(default=4, ge=0, le=20)
    max_sql_subqueries: int = Field(default=3, ge=0, le=20)


class LimitsConfig(StrictModel):
    max_query_rows: int = Field(default=1000, ge=1)
    max_schema_relations: int = Field(default=12, ge=1, le=64)
    max_concurrent_queries: int = Field(default=5, ge=1)
    max_queries_per_tenant_per_minute: int = Field(default=30, ge=1, le=10000)
    max_ai_tokens_per_tenant_per_day: int = Field(default=100_000, ge=1, le=100_000_000)
    duplicate_query_cache_ttl_seconds: int = Field(default=15, ge=0, le=300)
    max_report_size_mb: int = Field(default=20, ge=1)


class ApplicationConfig(StrictModel):
    environment: Literal["local", "demo", "staging", "uat", "production"]
    app: AppConfig
    api: ApiConfig
    database: DatabaseConfig
    ai: AIConfig
    search: SearchConfig
    cache: CacheConfig
    queue: QueueConfig
    storage: StorageConfig
    identity: IdentityConfig
    telemetry: TelemetryConfig
    security: SecurityConfig
    limits: LimitsConfig
