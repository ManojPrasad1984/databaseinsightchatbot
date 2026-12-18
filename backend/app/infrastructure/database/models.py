
import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    cast,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import VECTOR

from app.infrastructure.database.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class Tenant(TimestampMixin, Base):
    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    identity_tenant_id: Mapped[str | None] = mapped_column(String(36))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    __table_args__ = (
        UniqueConstraint("identity_tenant_id", name="uq_tenants_identity_tenant_id"),
        Index("ix_tenants_is_active", "is_active"),
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    identity_provider: Mapped[str] = mapped_column(
        String(50), default="local", nullable=False
    )
    identity_subject: Mapped[str | None] = mapped_column(String(255))
    is_tenant_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_users_id_tenant"),
        UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        UniqueConstraint(
            "tenant_id",
            "identity_provider",
            "identity_subject",
            name="uq_users_tenant_identity_subject",
        ),
        Index("ix_users_tenant_active", "tenant_id", "is_active"),
    )


class DataSource(TimestampMixin, Base):
    __tablename__ = "data_sources"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    database_type: Mapped[str] = mapped_column(String(50), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int | None] = mapped_column(Integer)
    database_name: Mapped[str] = mapped_column(String(255), nullable=False)
    username: Mapped[str | None] = mapped_column(String(255))
    secret_reference: Mapped[str | None] = mapped_column(String(500))
    ssl_mode: Mapped[str] = mapped_column(
        String(20), default="require", server_default="require", nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    read_only_required: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_data_sources_id_tenant"),
        UniqueConstraint("tenant_id", "name", name="uq_data_sources_tenant_name"),
        CheckConstraint(
            "ssl_mode IN ('disable', 'require', 'verify-full')",
            name="ck_data_sources_ssl_mode",
        ),
        Index("ix_data_sources_tenant_active", "tenant_id", "is_active"),
    )


class DataSourceSchemaSnapshot(TimestampMixin, Base):
    __tablename__ = "data_source_schema_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    data_source_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    schema_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    relation_count: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["data_source_id", "tenant_id"],
            ["data_sources.id", "data_sources.tenant_id"],
            ondelete="RESTRICT",
            name="fk_data_source_schema_snapshots_source_tenant",
        ),
        UniqueConstraint("id", "tenant_id", name="uq_schema_snapshots_id_tenant"),
        UniqueConstraint(
            "data_source_id",
            "tenant_id",
            "schema_hash",
            name="uq_schema_snapshots_source_version",
        ),
        CheckConstraint("relation_count >= 0", name="ck_schema_snapshots_relation_count"),
        Index(
            "ix_schema_snapshots_tenant_source_discovered",
            "tenant_id",
            "data_source_id",
            "discovered_at",
        ),
    )


class SchemaEmbedding(Base):
    """Tenant-scoped cached relation vectors for a discovered schema version."""

    __tablename__ = "schema_embeddings"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    data_source_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    schema_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(200), nullable=False)
    relation_key: Mapped[str] = mapped_column(String(512), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(VECTOR(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["data_source_id", "tenant_id"],
            ["data_sources.id", "data_sources.tenant_id"],
            ondelete="CASCADE",
            name="fk_schema_embeddings_source_tenant",
        ),
        UniqueConstraint(
            "data_source_id",
            "tenant_id",
            "schema_hash",
            "embedding_model",
            "relation_key",
            name="uq_schema_embeddings_source_version_model_relation",
        ),
        Index(
            "ix_schema_embeddings_tenant_source_version",
            "tenant_id",
            "data_source_id",
            "schema_hash",
            "embedding_model",
        ),
        Index(
            "ix_schema_embeddings_embedding_hnsw",
            cast(embedding, VECTOR(768)).label("embedding"),
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_where=text("vector_dims(embedding) = 768"),
        ),
    )


class Conversation(TimestampMixin, Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str | None] = mapped_column(String(300))
    is_archived: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["users.id", "users.tenant_id"],
            ondelete="RESTRICT",
            name="fk_conversations_user_tenant",
        ),
        UniqueConstraint("id", "tenant_id", name="uq_conversations_id_tenant"),
        Index("ix_conversations_tenant_user_created", "tenant_id", "user_id", "created_at"),
    )


class Message(TimestampMixin, Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    role: Mapped[str] = mapped_column(String(30), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "tenant_id"],
            ["conversations.id", "conversations.tenant_id"],
            ondelete="CASCADE",
            name="fk_messages_conversation_tenant",
        ),
        CheckConstraint(
            "role IN ('system', 'user', 'assistant', 'tool')",
            name="ck_messages_role",
        ),
        CheckConstraint(
            "token_count IS NULL OR token_count >= 0",
            name="ck_messages_token_count",
        ),
        Index("ix_messages_tenant_conversation_created", "tenant_id", "conversation_id", "created_at"),
    )


class QueryHistory(TimestampMixin, Base):
    __tablename__ = "query_history"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    data_source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    question: Mapped[str | None] = mapped_column(Text)
    generated_sql: Mapped[str | None] = mapped_column(Text)
    execution_status: Mapped[str] = mapped_column(
        String(30), default="pending", nullable=False
    )
    execution_duration_ms: Mapped[int | None] = mapped_column(Integer)
    rows_returned: Mapped[int | None] = mapped_column(Integer)
    ai_tokens_used: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(100))

    __table_args__ = (
        ForeignKeyConstraint(
    ["conversation_id", "tenant_id"],
    ["conversations.id", "conversations.tenant_id"],
    ondelete="RESTRICT",
    name="fk_query_history_conversation_tenant",
        ),
        ForeignKeyConstraint(
            ["user_id", "tenant_id"],
            ["users.id", "users.tenant_id"],
            ondelete="RESTRICT",
            name="fk_query_history_user_tenant",
        ),
        ForeignKeyConstraint(
            ["data_source_id", "tenant_id"],
            ["data_sources.id", "data_sources.tenant_id"],
            ondelete="RESTRICT",
            name="fk_query_history_data_source_tenant",
        ),
        CheckConstraint(
            "execution_duration_ms IS NULL OR execution_duration_ms >= 0",
            name="ck_query_history_duration",
        ),
        CheckConstraint(
            "rows_returned IS NULL OR rows_returned >= 0",
            name="ck_query_history_rows",
        ),
        CheckConstraint(
            "ai_tokens_used IS NULL OR ai_tokens_used >= 0",
            name="ck_query_history_ai_tokens",
        ),
        Index("ix_query_history_tenant_created", "tenant_id", "created_at"),
        Index("ix_query_history_tenant_user_created", "tenant_id", "user_id", "created_at"),
        Index("ix_query_history_tenant_status", "tenant_id", "execution_status"),
    )


class TenantQueryRateWindow(Base):
    __tablename__ = "tenant_query_rate_windows"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("request_count >= 1", name="ck_tenant_query_rate_count"),
    )


class TenantAITokenUsage(Base):
    __tablename__ = "tenant_ai_token_usage"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    usage_date: Mapped[date] = mapped_column(Date, primary_key=True)
    reserved_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    used_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        CheckConstraint("reserved_tokens >= 0", name="ck_tenant_ai_reserved_tokens"),
        CheckConstraint("used_tokens >= 0", name="ck_tenant_ai_used_tokens"),
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["actor_user_id", "tenant_id"],
            ["users.id", "users.tenant_id"],
            ondelete="RESTRICT",
            name="fk_audit_logs_actor_tenant",
        ),
        Index("ix_audit_logs_tenant_occurred", "tenant_id", "occurred_at"),
        Index("ix_audit_logs_tenant_event", "tenant_id", "event_type"),
    )
