import pytest

from app.core.settings import get_settings
from app.core.config_validator import validate_configuration


def test_local_configuration_loads():
    settings = get_settings("local")

    assert settings.environment == "local"
    assert settings.ai.provider == "ollama"
    assert settings.identity.provider == "development"
    assert settings.storage.provider == "local"
    assert settings.limits.max_queries_per_tenant_per_minute == 30
    assert settings.limits.max_ai_tokens_per_tenant_per_day == 100_000


def test_demo_configuration_loads():
    settings = get_settings("demo")

    assert settings.environment == "demo"
    assert settings.ai.provider == "azure_openai"
    assert settings.identity.provider == "entra"
    assert settings.storage.provider == "azure_blob"


def test_production_configuration_loads():
    settings = get_settings("production")

    assert settings.environment == "production"
    assert settings.ai.provider == "azure_openai"
    assert settings.identity.provider == "entra"
    assert settings.database.ssl_mode == "verify-full"


@pytest.mark.parametrize(
    ("environment", "expected_concurrency", "expected_daily_tokens"),
    [("staging", 4, 50_000), ("uat", 6, 75_000)],
)
def test_preproduction_profiles_inherit_deployed_security_and_set_limits(
    environment, expected_concurrency, expected_daily_tokens
):
    settings = get_settings(environment)

    assert settings.environment == environment
    assert settings.ai.provider == "azure_openai"
    assert settings.identity.provider == "entra"
    assert settings.database.ssl_mode == "verify-full"
    assert settings.security.allowed_source_endpoints == []
    assert settings.security.allow_mock_ai is False
    assert settings.security.allow_development_identity is False
    assert settings.limits.max_concurrent_queries == expected_concurrency
    assert settings.limits.max_ai_tokens_per_tenant_per_day == expected_daily_tokens


def test_invalid_environment_is_rejected():
    from app.core.config_loader import load_configuration

    with pytest.raises(ValueError):
        load_configuration("invalid")


def test_source_host_allowlist_can_be_supplied_as_environment_setting(monkeypatch):
    from app.core.config_loader import load_configuration

    monkeypatch.setenv("DATA_SOURCE_ALLOWED_ENDPOINTS", "db1.internal:5432, 10.2.0.4:3306")
    loaded = load_configuration("production")

    assert loaded["security"]["allowed_source_endpoints"] == ["db1.internal:5432", "10.2.0.4:3306"]


def test_production_rejects_mock_ai():
    settings = get_settings("production")
    data = settings.model_dump()

    data["ai"]["provider"] = "mock"

    with pytest.raises(ValueError, match="Mock AI"):
        validate_configuration(data)


def test_production_rejects_development_identity():
    settings = get_settings("production")
    data = settings.model_dump()

    data["identity"]["provider"] = "development"

    with pytest.raises(ValueError, match="Development identity"):
        validate_configuration(data)


def test_read_only_enforcement_cannot_be_disabled():
    settings = get_settings("local")
    data = settings.model_dump()

    data["security"]["enforce_read_only_queries"] = False

    with pytest.raises(ValueError, match="Read-only"):
        validate_configuration(data)
