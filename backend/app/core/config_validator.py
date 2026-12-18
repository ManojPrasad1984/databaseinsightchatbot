from pydantic import ValidationError

from app.core.config import ApplicationConfig


DEPLOYED_ENVIRONMENTS = {"demo", "staging", "uat", "production"}


def validate_configuration(data: dict) -> ApplicationConfig:
    """Validate configuration structure and environment safety rules."""

    config = ApplicationConfig.model_validate(data)

    if config.environment in DEPLOYED_ENVIRONMENTS:
        if config.ai.provider == "mock":
            raise ValueError(
                "Mock AI provider is not permitted in deployed environments."
            )

        if config.identity.provider == "development":
            raise ValueError(
                "Development identity is not permitted in deployed environments."
            )

        if config.storage.provider == "local":
            raise ValueError(
                "Local filesystem storage is not permitted in deployed environments."
            )

        if config.security.allow_mock_ai:
            raise ValueError(
                "allow_mock_ai must be false in deployed environments."
            )

        if config.security.allow_development_identity:
            raise ValueError(
                "allow_development_identity must be false in deployed environments."
            )

    if not config.security.enforce_read_only_queries:
        raise ValueError("Read-only query enforcement must remain enabled.")

    if not config.security.require_sql_validation:
        raise ValueError("SQL validation must remain enabled.")

    return config
