"""Fail-closed checks for production-only runtime configuration."""

import os
from collections.abc import Mapping

from app.core.config import ApplicationConfig
from app.core.config_validator import DEPLOYED_ENVIRONMENTS
from app.providers.ai import create_ai_provider


async def validate_runtime_configuration(
    settings: ApplicationConfig,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Reject incomplete production security and provider settings at startup."""
    if settings.environment not in DEPLOYED_ENVIRONMENTS:
        return

    environment = os.environ if environ is None else environ
    if settings.database.ssl_mode not in {"require", "verify-full"}:
        raise RuntimeError("Platform database TLS must be required in deployed environments.")
    if not settings.security.allowed_source_endpoints:
        raise RuntimeError("Approved source database endpoints must be configured.")
    if not environment.get(settings.identity.tenant_id_env) or not environment.get(
        settings.identity.audience_env
    ):
        raise RuntimeError("Microsoft Entra issuer and audience settings are required.")
    if (
        settings.telemetry.enabled
        and settings.telemetry.provider == "application_insights"
        and not settings.telemetry.connection_string
        and not environment.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "").strip()
    ):
        raise RuntimeError("Application Insights connection string is required.")

    selected_provider = environment.get("AI_PROVIDER", settings.ai.provider).strip().lower()
    if selected_provider != settings.ai.provider or selected_provider not in {
        "azure_openai",
        "openai",
    }:
        raise RuntimeError("The configured production AI provider cannot be overridden or use a local provider.")

    provider = None
    try:
        provider = create_ai_provider(settings.ai, environment)
        if not provider.model.strip() or provider.model.casefold() in {
            "development-placeholder",
            "placeholder",
            "changeme",
        }:
            raise ValueError("A deployed AI model name is required.")
    except Exception as exc:
        raise RuntimeError("Production AI provider configuration is incomplete.") from exc
    finally:
        if provider is not None:
            await provider.aclose()
