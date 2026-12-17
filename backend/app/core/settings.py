import os
from functools import lru_cache

from app.core.config import ApplicationConfig
from app.core.config_loader import load_configuration
from app.core.config_validator import validate_configuration


@lru_cache(maxsize=3)
def get_settings(environment: str | None = None) -> ApplicationConfig:
    """Load and validate application settings for the selected environment."""

    selected_environment = (
        environment or os.getenv("APP_ENV", "local")
    ).strip().lower()

    configuration_data = load_configuration(selected_environment)

    return validate_configuration(configuration_data)


def clear_settings_cache() -> None:
    """Clear cached settings, primarily for tests."""
    get_settings.cache_clear()
