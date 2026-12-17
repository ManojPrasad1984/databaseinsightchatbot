
from contextlib import asynccontextmanager

from app.core.runtime_validation import validate_runtime_configuration
from app.core.settings import get_settings
from app.core.telemetry import configure_application_telemetry
from app.infrastructure.database.engine import get_database_engine


def create_app():
    """Build FastAPI after configuring telemetry instrumentation."""

    settings = get_settings()
    configure_application_telemetry(settings)

    # Importing FastAPI itself only after configuring Azure Monitor ensures its
    # instrumentation is active for the application instance.
    from fastapi import FastAPI

    from app.api.v1.router import api_router

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Manage application startup and shutdown resources."""
        del app
        await validate_runtime_configuration(settings)
        get_database_engine()
        yield
        await get_database_engine().dispose()

    application = FastAPI(
        title=settings.app.name,
        version=settings.app.version,
        description="Enterprise AI-powered database intelligence platform",
        debug=settings.app.debug,
        lifespan=lifespan,
    )
    application.include_router(api_router, prefix=settings.api.prefix)

    @application.get("/", tags=["Root"])
    async def root():
        return {
            "application": settings.app.name,
            "version": settings.app.version,
            "environment": settings.environment,
            "status": "running",
        }

    return application


app = create_app()
