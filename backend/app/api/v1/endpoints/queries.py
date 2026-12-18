"""Tenant-scoped natural-language query endpoint."""

import asyncio
import os
from datetime import datetime
from time import perf_counter
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.query_agent import QueryAgentResult, SchemaQueryAgent
from app.agents.chat_agent import answer_general_question
from app.api.authentication import get_current_user
from app.api.dependencies import get_db_session
from app.core.settings import get_settings
from app.infrastructure.database.concurrency import acquire_global_query_slot
from app.infrastructure.database.tenant_rate_limit import acquire_tenant_query_slot
from app.infrastructure.database.session import get_session_factory
from app.infrastructure.database.tenant_ai_budget import (
    TenantAITokenBudget,
    TenantAITokenBudgetExceeded,
)
from app.infrastructure.database.models import DataSource, QueryHistory, User
from app.providers.ai import AIProviderError, create_ai_provider
from app.providers.embeddings import EmbeddingProviderError, create_embedding_provider
from app.providers.source_database import (
    create_source_engine,
    discover_source_schema,
    settings_from_data_source,
    validate_source_host_policy,
)
from app.services.schema_catalog import (
    get_latest_schema_snapshot,
    persist_schema_snapshot,
    schema_fingerprint,
    schema_snapshot_from_dict,
)
from app.services.question_routing import (
    CLASSIFIER_MAX_TOKENS,
    READ_ONLY_REFUSAL,
    QuestionRoute,
    classify_question,
    classify_question_with_ai,
    is_write_request,
    mentions_data_subject,
)
from app.services.question_suggestions import suggest_questions
from app.services.schema_retrieval import retrieve_schema
from app.services.query_response_cache import query_response_cache
from app.services.schema_embeddings import (
    ensure_relation_embeddings,
    find_semantic_relation_scores,
)

router = APIRouter(prefix="/queries", tags=["Queries"])
_query_slots = asyncio.Semaphore(get_settings().limits.max_concurrent_queries)


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_source_id: UUID | None = None
    question: str = Field(min_length=1, max_length=2000)


class QueryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: UUID
    schema_snapshot_id: UUID | None = None
    status: str
    message: str
    ai_tokens_used: int | None = None
    generated_sql: str | None = None
    data: dict | None = None
    suggestions: list[str] = Field(default_factory=list)


class QueryHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: UUID
    data_source_id: UUID | None
    question: str | None
    generated_sql: str | None
    status: str
    execution_duration_ms: int | None
    rows_returned: int | None
    ai_tokens_used: int | None
    error_code: str | None
    created_at: datetime


class QueryHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[QueryHistoryItem]
    limit: int
    offset: int


@router.get("/history", response_model=QueryHistoryResponse)
async def list_query_history(
    limit: int = 20,
    offset: int = 0,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> QueryHistoryResponse:
    """Return only the authenticated user's recent query records."""

    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Limit must be between 1 and 100 and offset cannot be negative.",
        )
    result = await session.execute(
        select(QueryHistory)
        .where(
            QueryHistory.tenant_id == user.tenant_id,
            QueryHistory.user_id == user.id,
        )
        .order_by(QueryHistory.created_at.desc(), QueryHistory.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return QueryHistoryResponse(
        items=[
            QueryHistoryItem(
                query_id=item.id,
                data_source_id=item.data_source_id,
                question=item.question,
                generated_sql=item.generated_sql,
                status=item.execution_status,
                execution_duration_ms=item.execution_duration_ms,
                rows_returned=item.rows_returned,
                ai_tokens_used=item.ai_tokens_used,
                error_code=item.error_code,
                created_at=item.created_at,
            )
            for item in result.scalars().all()
        ],
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=QueryResponse)
async def ask_database(
    request: QueryRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> QueryResponse:
    """Answer a general question or run an explicitly requested data query."""

    settings = get_settings()
    if not settings.security.enforce_read_only_queries or not settings.security.require_sql_validation:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Secure query execution is not enabled.",
        )

    write_request = is_write_request(request.question)
    route = QuestionRoute.GENERAL if write_request else classify_question(request.question)
    if route == QuestionRoute.DATA and request.data_source_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Select a data source for questions about database records.",
        )
    data_source = None
    if route == QuestionRoute.DATA:
        source_result = await session.execute(
            select(DataSource).where(
                DataSource.id == request.data_source_id,
                DataSource.tenant_id == user.tenant_id,
                DataSource.is_active.is_(True),
            )
        )
        data_source = source_result.scalar_one_or_none()
        if data_source is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Data source was not found.",
            )

    cache_key = query_response_cache.key(
        user.tenant_id,
        user.id,
        request.data_source_id,
        request.question,
    )

    async def execute_once() -> QueryResponse:
        if _query_slots.locked():
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="The query service is at its concurrency limit. Try again shortly.",
                headers={"Retry-After": "1"},
            )
        async with _query_slots:
            # Close source lookup before rate admission; retain the global
            # transaction lock only while one uncached operation is running.
            await session.commit()
            await _set_tenant_context(session, user.tenant_id)
            has_tenant_slot = await acquire_tenant_query_slot(
                session,
                user.tenant_id,
                settings.limits.max_queries_per_tenant_per_minute,
            )
            await _set_tenant_context(session, user.tenant_id)
            if not has_tenant_slot:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="This tenant has reached its query rate limit. Try again next minute.",
                    headers={"Retry-After": "60"},
                )
            has_global_slot = await acquire_global_query_slot(
                session,
                settings.limits.max_concurrent_queries,
            )
            if not has_global_slot:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="The query service is at its shared concurrency limit. Try again shortly.",
                    headers={"Retry-After": "1"},
                )
            resolved_route = route
            intent_tokens = 0
            if (
                resolved_route == QuestionRoute.GENERAL
                and request.data_source_id is not None
                and not write_request
            ):
                classifier_provider = None
                try:
                    classifier_config = settings.ai.model_copy(
                        update={"max_tokens": min(settings.ai.max_tokens, CLASSIFIER_MAX_TOKENS)}
                    )
                    classifier_provider = create_ai_provider(classifier_config)
                    selected_provider = os.environ.get(
                        "AI_PROVIDER", settings.ai.provider
                    ).strip().lower()
                    token_budget = None
                    if selected_provider in {"azure_openai", "openai"}:
                        token_budget = TenantAITokenBudget(
                            user.tenant_id,
                            settings.limits.max_ai_tokens_per_tenant_per_day,
                            get_session_factory(),
                        )
                    resolved_route, used_tokens = await classify_question_with_ai(
                        request.question,
                        classifier_provider,
                        token_budget,
                    )
                    intent_tokens = used_tokens or 0
                except (AIProviderError, TenantAITokenBudgetExceeded):
                    # Preserve general-chat behavior if the optional intent
                    # check is unavailable or the tenant budget is exhausted.
                    resolved_route = QuestionRoute.GENERAL
                finally:
                    if classifier_provider is not None:
                        try:
                            await classifier_provider.aclose()
                        except Exception:
                            pass

            if resolved_route == QuestionRoute.GENERAL:
                response = await _run_general_question(
                    request,
                    user,
                    session,
                    settings,
                    read_only_refusal=write_request,
                )
                if (
                    request.data_source_id is not None
                    and not write_request
                    and response.status == "answered"
                    and mentions_data_subject(request.question)
                ):
                    # The question names business data but was answered as
                    # chat: offer concrete data questions from this source.
                    response.suggestions = await _schema_suggestions(
                        session, user.tenant_id, request.data_source_id, request.question
                    )
            else:
                if request.data_source_id is None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="Select a data source for questions about database records.",
                    )
                resolved_source = data_source
                if resolved_source is None:
                    source_result = await session.execute(
                        select(DataSource).where(
                            DataSource.id == request.data_source_id,
                            DataSource.tenant_id == user.tenant_id,
                            DataSource.is_active.is_(True),
                        )
                    )
                    resolved_source = source_result.scalar_one_or_none()
                if resolved_source is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Data source was not found.",
                    )
                response = await _run_query(
                    request, user, session, resolved_source, settings
                )

            if intent_tokens:
                response.ai_tokens_used = (response.ai_tokens_used or 0) + intent_tokens
                await _set_tenant_context(session, user.tenant_id)
                history_result = await session.execute(
                    select(QueryHistory).where(
                        QueryHistory.id == response.query_id,
                        QueryHistory.tenant_id == user.tenant_id,
                        QueryHistory.user_id == user.id,
                    )
                )
                history = history_result.scalar_one_or_none()
                if history is not None:
                    history.ai_tokens_used = response.ai_tokens_used
                    await session.commit()
            return response

    return await query_response_cache.get_or_create(
        cache_key,
        settings.limits.duplicate_query_cache_ttl_seconds,
        execute_once,
    )


async def _schema_suggestions(
    session: AsyncSession,
    tenant_id: UUID,
    data_source_id: UUID,
    question: str,
) -> list[str]:
    """Suggest answerable questions from the stored schema snapshot only."""

    try:
        await _set_tenant_context(session, tenant_id)
        stored = await get_latest_schema_snapshot(session, tenant_id, data_source_id)
        if stored is None:
            return []
        schema = schema_snapshot_from_dict(stored.schema_json)
        return suggest_questions(retrieve_schema(schema, question, 8))
    except Exception:
        # Suggestions are optional; never fail an answered question for them.
        return []


async def _set_tenant_context(session: AsyncSession, tenant_id: UUID) -> None:
    """Restore transaction-local PostgreSQL RLS context after a commit."""
    session.info["tenant_id"] = tenant_id
    await session.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.identity_lookup', 'off', true)"
        ),
        {"tenant_id": str(tenant_id)},
    )


async def _run_general_question(
    request: QueryRequest,
    user: User,
    session: AsyncSession,
    settings,
    read_only_refusal: bool = False,
) -> QueryResponse:
    """Ask the configured LLM without connecting to any data source."""

    history = QueryHistory(
        tenant_id=user.tenant_id,
        user_id=user.id,
        data_source_id=None,
        question=request.question,
        execution_status="pending",
    )
    session.add(history)
    await session.flush()
    started = perf_counter()
    provider = None
    token_count = None
    if read_only_refusal:
        # Answer write requests deterministically: a model reply could
        # suggest rephrasing them into a narrower delete or update.
        history.execution_status = "answered"
        history.execution_duration_ms = 0
        await session.commit()
        return QueryResponse(
            query_id=history.id,
            status="answered",
            message=READ_ONLY_REFUSAL,
        )
    try:
        generic_ai_config = settings.ai.model_copy(
            update={"max_tokens": min(settings.ai.max_tokens, 500)}
        )
        provider = create_ai_provider(generic_ai_config)
        selected_provider = os.environ.get("AI_PROVIDER", settings.ai.provider).strip().lower()
        token_budget = None
        if selected_provider in {"azure_openai", "openai"}:
            token_budget = TenantAITokenBudget(
                user.tenant_id,
                settings.limits.max_ai_tokens_per_tenant_per_day,
                get_session_factory(),
            )
        answer, token_count = await answer_general_question(
            provider,
            request.question,
            token_budget,
            max_completion_tokens=generic_ai_config.max_tokens,
            data_source_selected=request.data_source_id is not None,
        )
        history.execution_status = "answered"
        history.ai_tokens_used = token_count
        message = answer
        response_status = "answered"
    except AIProviderError:
        history.execution_status = "error"
        history.error_code = "chat_provider_unavailable"
        selected_provider = os.environ.get("AI_PROVIDER", settings.ai.provider).strip().lower()
        if selected_provider == "ollama":
            message = (
                "The configured Ollama provider is unavailable. Start Ollama and download "
                "the configured model, then try again."
            )
        elif selected_provider == "openai":
            message = (
                "The OpenAI request failed. Check the model name, API project access, "
                "and billing configuration, then try again."
            )
        elif selected_provider == "azure_openai":
            message = (
                "The Azure OpenAI request failed. Check the deployment name, endpoint, "
                "and API access, then try again."
            )
        else:
            message = "The configured AI provider is unavailable. Check its local configuration and try again."
        response_status = "error"
    except TenantAITokenBudgetExceeded:
        history.execution_status = "budget_exceeded"
        history.error_code = "tenant_ai_token_budget_exceeded"
        message = "This tenant has reached its daily AI token limit. Try again tomorrow."
        response_status = "budget_exceeded"
    except Exception:
        history.execution_status = "error"
        history.error_code = "chat_service_unavailable"
        message = "The general chat request could not be completed. Try again shortly."
        response_status = "error"
    finally:
        history.execution_duration_ms = max(0, int((perf_counter() - started) * 1000))
        if provider is not None:
            try:
                await provider.aclose()
            except Exception:
                pass
    await session.commit()
    return QueryResponse(
        query_id=history.id,
        status=response_status,
        message=message,
        ai_tokens_used=token_count,
    )


async def _run_query(
    request: QueryRequest,
    user: User,
    session: AsyncSession,
    data_source: DataSource,
    settings,
) -> QueryResponse:
    """Run and persist one query while holding a process-wide execution slot."""

    history = QueryHistory(
        tenant_id=user.tenant_id,
        user_id=user.id,
        data_source_id=data_source.id,
        question=request.question,
        execution_status="pending",
    )
    session.add(history)
    await session.flush()

    started = perf_counter()
    engine = None
    ai_provider = None
    embedding_provider = None
    schema_snapshot_id = None
    try:
        source_settings = settings_from_data_source(data_source, user.tenant_id)
        validate_source_host_policy(
            source_settings.host,
            source_settings.port,
            source_settings.database_type,
            settings.environment,
            settings.security.allowed_source_endpoints,
        )
        engine = create_source_engine(source_settings)
        stored_schema = await get_latest_schema_snapshot(
            session, user.tenant_id, data_source.id
        )
        if stored_schema is None:
            schema = await discover_source_schema(
                engine,
                source_settings.database_type,
            )
            schema_snapshot_id = await persist_schema_snapshot(
                session,
                user.tenant_id,
                data_source.id,
                schema,
            )
        else:
            schema_snapshot_id = stored_schema.id
            schema = schema_snapshot_from_dict(stored_schema.schema_json)
        ai_provider = create_ai_provider(settings.ai)
        token_budget = None
        selected_ai_provider = os.environ.get("AI_PROVIDER", settings.ai.provider).strip().lower()
        if selected_ai_provider in {"azure_openai", "openai"}:
            token_budget = TenantAITokenBudget(
                user.tenant_id,
                settings.limits.max_ai_tokens_per_tenant_per_day,
                get_session_factory(),
            )
        try:
            embedding_provider = create_embedding_provider(settings.search)
        except ValueError:
            # Optional semantic retrieval must not take the safe lexical path down.
            embedding_provider = None
        semantic_scores = None
        if embedding_provider is not None:
            try:
                embedding_model = getattr(embedding_provider, "model", None)
                if not isinstance(embedding_model, str) or not embedding_model.strip():
                    raise EmbeddingProviderError("Embedding model identity is invalid.")
                schema_hash = schema_fingerprint(schema)
                await ensure_relation_embeddings(
                    session,
                    user.tenant_id,
                    data_source.id,
                    schema_hash,
                    schema,
                    embedding_provider,
                )
                question_vectors = await embedding_provider.embed([request.question])
                if len(question_vectors) != 1:
                    raise EmbeddingProviderError("Question embedding response was incomplete.")
                semantic_scores = await find_semantic_relation_scores(
                    session,
                    user.tenant_id,
                    data_source.id,
                    schema_hash,
                    embedding_model,
                    question_vectors[0],
                )
            except (EmbeddingProviderError, ValueError):
                semantic_scores = None
        agent = SchemaQueryAgent(
            ai_provider,
            engine,
            source_settings.database_type,
            max_rows=settings.limits.max_query_rows,
            max_schema_relations=settings.limits.max_schema_relations,
            embedding_provider=None,
            max_result_bytes=settings.limits.max_report_size_mb * 1024 * 1024,
            semantic_scores=semantic_scores,
            token_budget=token_budget,
            max_completion_tokens=settings.ai.max_tokens,
            max_sql_ast_nodes=settings.security.max_sql_ast_nodes,
            max_sql_joins=settings.security.max_sql_joins,
            max_sql_subqueries=settings.security.max_sql_subqueries,
        )
        result = await agent.run(request.question, schema)
    except Exception:
        result = QueryAgentResult(
            status="error",
            message="The query service could not reach the configured data source or AI provider.",
        )
    finally:
        if ai_provider is not None:
            try:
                await ai_provider.aclose()
            except Exception:
                pass
        if embedding_provider is not None:
            try:
                await embedding_provider.aclose()
            except Exception:
                pass
        if engine is not None:
            try:
                await engine.dispose()
            except Exception:
                pass

    history.execution_status = result.status
    history.generated_sql = result.generated_sql
    history.execution_duration_ms = max(0, int((perf_counter() - started) * 1000))
    history.rows_returned = result.data.get("row_count") if result.data else None
    history.ai_tokens_used = result.token_count
    if result.status == "rejected":
        history.error_code = "sql_validation_rejected"
    elif result.status == "clarification":
        history.error_code = "schema_clarification_needed"
    elif result.status == "error":
        history.error_code = "query_service_unavailable"
    elif result.status == "budget_exceeded":
        history.error_code = "tenant_ai_token_budget_exceeded"
    await session.commit()

    return QueryResponse(
        query_id=history.id,
        schema_snapshot_id=schema_snapshot_id,
        status=result.status,
        message=result.message,
        ai_tokens_used=result.token_count,
        generated_sql=result.generated_sql,
        data=result.data,
        suggestions=list(result.suggestions),
    )
