import pytest

from app.core.settings import get_settings
from app.core.telemetry import configure_application_telemetry


def test_local_console_telemetry_does_not_export_even_if_connection_string_is_present():
    settings = get_settings("local")

    assert configure_application_telemetry(
        settings,
        {"APPLICATIONINSIGHTS_CONNECTION_STRING": "not-used"},
    ) is False


def test_application_insights_is_sampled_and_sql_instrumentation_is_disabled(monkeypatch):
    settings = get_settings("production")
    calls = []

    def configure(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr("azure.monitor.opentelemetry.configure_azure_monitor", configure)

    configured = configure_application_telemetry(
        settings,
        {"APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=test-only"},
    )

    assert configured is True
    assert calls == [{
        "connection_string": "InstrumentationKey=test-only",
        "enable_live_metrics": False,
        "disable_offline_storage": True,
        "sampling_ratio": 0.05,
        "logger_name": "database-insight-ai",
        "instrumentation_options": {"sqlalchemy": {"enabled": False}},
    }]


def test_application_insights_requires_a_connection_string():
    settings = get_settings("production")

    with pytest.raises(RuntimeError, match="connection string is required"):
        configure_application_telemetry(settings, {})


def test_exporter_errors_do_not_expose_connection_string(monkeypatch):
    settings = get_settings("production")

    def fail(**_kwargs):
        raise RuntimeError("InstrumentationKey=secret-value")

    monkeypatch.setattr("azure.monitor.opentelemetry.configure_azure_monitor", fail)

    with pytest.raises(RuntimeError, match="could not be configured") as error:
        configure_application_telemetry(
            settings,
            {"APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=secret-value"},
        )
    assert "secret-value" not in str(error.value)
    assert error.value.__cause__ is None
