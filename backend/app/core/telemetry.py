"""Opt-in, secret-safe Azure Monitor OpenTelemetry bootstrap."""

import os
from collections.abc import Mapping

from app.core.config import ApplicationConfig


def configure_application_telemetry(
    settings: ApplicationConfig,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Configure Azure Monitor only for an explicitly enabled profile.

    Local development uses the console profile and never exports telemetry.
    Production exporters are sampled, do not keep offline retry files, and do
    not instrument SQLAlchemy statements that could contain sensitive SQL.
    """

    telemetry = settings.telemetry
    if not telemetry.enabled or telemetry.provider != "application_insights":
        return False

    environment = os.environ if environ is None else environ
    connection_string = (
        telemetry.connection_string.get_secret_value()
        if telemetry.connection_string is not None
        else environment.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "").strip()
    )
    if not connection_string:
        raise RuntimeError("Application Insights connection string is required.")

    try:
        from azure.monitor.opentelemetry import configure_azure_monitor

        configure_azure_monitor(
            connection_string=connection_string,
            enable_live_metrics=False,
            disable_offline_storage=True,
            sampling_ratio=telemetry.sampling_ratio,
            logger_name="database-insight-ai",
            instrumentation_options={"sqlalchemy": {"enabled": False}},
        )
    except Exception:
        # Avoid surfacing connection strings or exporter internals at startup.
        raise RuntimeError("Application Insights telemetry could not be configured.") from None
    return True
