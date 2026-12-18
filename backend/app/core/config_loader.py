import os
from pathlib import Path
from typing import Any

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIRECTORY = PROJECT_ROOT / "config"

SUPPORTED_ENVIRONMENTS = {"local", "demo", "staging", "uat", "production"}


def deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge configuration dictionaries."""
    result = base.copy()

    for key, value in override.items():
        if (
            key in result
            and isinstance(result[key], dict)
            and isinstance(value, dict)
        ):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value

    return result


def load_yaml(path: Path) -> dict[str, Any]:
    """Load a YAML file and validate its root structure."""
    if not path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    if not isinstance(data, dict):
        raise ValueError(f"Configuration root must be a mapping: {path}")

    return data


def load_configuration(environment: str | None = None) -> dict:
    """Load base configuration and the selected environment profile."""
    selected_environment = (
        environment or os.getenv("APP_ENV", "local")
    ).strip().lower()

    if selected_environment not in SUPPORTED_ENVIRONMENTS:
        raise ValueError(
            f"Unsupported APP_ENV '{selected_environment}'. "
            f"Supported values: {sorted(SUPPORTED_ENVIRONMENTS)}"
        )

    base_config = load_yaml(CONFIG_DIRECTORY / "base.yaml")
    environment_config = load_yaml(CONFIG_DIRECTORY / f"{selected_environment}.yaml")
    parent_environment = environment_config.pop("extends", None)
    if parent_environment is not None:
        if parent_environment not in SUPPORTED_ENVIRONMENTS or parent_environment == selected_environment:
            raise ValueError(f"Invalid parent environment for '{selected_environment}'.")
        parent_config = load_yaml(CONFIG_DIRECTORY / f"{parent_environment}.yaml")
        if "extends" in parent_config:
            raise ValueError("Environment profiles may extend only one profile level.")
        merged_config = deep_merge(base_config, parent_config)
        merged_config = deep_merge(merged_config, environment_config)
    else:
        merged_config = deep_merge(base_config, environment_config)
    merged_config["environment"] = selected_environment

    allowed_source_endpoints = os.getenv("DATA_SOURCE_ALLOWED_ENDPOINTS")
    if allowed_source_endpoints is not None:
        merged_config.setdefault("security", {})["allowed_source_endpoints"] = [
            host.strip()
            for host in allowed_source_endpoints.split(",")
            if host.strip()
        ]

    return merged_config
