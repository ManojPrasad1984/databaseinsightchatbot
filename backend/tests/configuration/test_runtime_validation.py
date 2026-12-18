import asyncio

import pytest

from app.core.config import ApplicationConfig
from app.core.settings import get_settings
from app.core.runtime_validation import validate_runtime_configuration


def _production_settings():
    settings = ApplicationConfig.model_validate(get_settings("production").model_dump())
    settings.security.allowed_source_endpoints = ["warehouse.example.internal:5432"]
    return settings


def _valid_environment():
    return {
        "AI_PROVIDER": "azure_openai",
        "AZURE_OPENAI_ENDPOINT": "https://example.openai.azure.com",
        "AZURE_OPENAI_API_KEY": "test-only-key-value",
        "AZURE_OPENAI_DEPLOYMENT": "analytics-deployment",
        "ENTRA_DIRECTORY_TENANT_ID": "11111111-1111-1111-1111-111111111111",
        "ENTRA_API_AUDIENCE": "api://database-insight-ai",
        "APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=00000000-0000-0000-0000-000000000000;IngestionEndpoint=https://example.invalid",
    }


def test_production_runtime_accepts_complete_secure_configuration():
    asyncio.run(validate_runtime_configuration(_production_settings(), _valid_environment()))


def test_production_runtime_rejects_disabled_database_tls():
    settings = _production_settings()
    settings.database.ssl_mode = "disable"

    with pytest.raises(RuntimeError, match="TLS must be required"):
        asyncio.run(validate_runtime_configuration(settings, _valid_environment()))


def test_production_runtime_rejects_missing_source_allowlist():
    settings = _production_settings()
    settings.security.allowed_source_endpoints = []

    with pytest.raises(RuntimeError, match="source database endpoints"):
        asyncio.run(validate_runtime_configuration(settings, _valid_environment()))


def test_production_runtime_rejects_local_ai_provider_override():
    environment = _valid_environment() | {"AI_PROVIDER": "mock"}

    with pytest.raises(RuntimeError, match="cannot be overridden"):
        asyncio.run(validate_runtime_configuration(_production_settings(), environment))


def test_production_runtime_rejects_missing_entra_settings():
    environment = _valid_environment()
    del environment["ENTRA_API_AUDIENCE"]

    with pytest.raises(RuntimeError, match="Entra issuer and audience"):
        asyncio.run(validate_runtime_configuration(_production_settings(), environment))


def test_production_runtime_rejects_missing_application_insights_connection_string():
    environment = _valid_environment()
    del environment["APPLICATIONINSIGHTS_CONNECTION_STRING"]

    with pytest.raises(RuntimeError, match="Application Insights"):
        asyncio.run(validate_runtime_configuration(_production_settings(), environment))


def test_local_runtime_does_not_require_production_secrets():
    asyncio.run(validate_runtime_configuration(get_settings("local"), {}))


@pytest.mark.parametrize("environment_name", ["staging", "uat"])
def test_preproduction_runtime_requires_deployed_environment_secrets(environment_name):
    settings = ApplicationConfig.model_validate(get_settings(environment_name).model_dump())

    with pytest.raises(RuntimeError, match="[Aa]pproved source database endpoints"):
        asyncio.run(validate_runtime_configuration(settings, _valid_environment()))
