import ssl

from sqlalchemy.engine import URL

from app.infrastructure.database import engine as database_engine


def test_create_engine_uses_container_database_overrides(monkeypatch):
    captured = {}

    def fake_create_async_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.delenv("DB_PASSWORD_ENV", raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-secret")
    monkeypatch.setenv("DB_HOST", "postgres")
    monkeypatch.setenv("DB_PORT", "5544")
    monkeypatch.setenv("DB_NAME", "platform_db")
    monkeypatch.setenv("DB_USERNAME", "platform_user")
    monkeypatch.setattr(database_engine, "create_async_engine", fake_create_async_engine)

    database_engine.create_database_engine()

    url = captured["url"]
    assert isinstance(url, URL)
    assert url.host == "postgres"
    assert url.port == 5544
    assert url.database == "platform_db"
    assert url.username == "platform_user"
    assert url.password == "test-secret"


def test_verify_full_mode_enforces_certificate_and_hostname_validation():
    connect_args = database_engine.postgresql_connect_args("verify-full", 30)

    assert isinstance(connect_args["ssl"], ssl.SSLContext)
    assert connect_args["ssl"].verify_mode == ssl.CERT_REQUIRED
    assert connect_args["ssl"].check_hostname is True
