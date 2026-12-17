
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.router import api_router
from app.core.settings import get_settings
from app.core.runtime_validation import validate_runtime_configuration
from app.infrastructure.database.engine import get_database_engine


settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Manage application startup and shutdown resources.
    """

    # Startup: initialize the database engine.
    await validate_runtime_configuration(settings)
    get_database_engine()

    yield

    # Shutdown: release database connections.
    await get_database_engine().dispose()


app = FastAPI(
    title=settings.app.name,
    version=settings.app.version,
    description="Enterprise AI-powered database intelligence platform",
    debug=settings.app.debug,
    lifespan=lifespan,
)

app.include_router(
    api_router,
    prefix=settings.api.prefix,
)


@app.get("/", tags=["Root"])
async def root():
    return {
        "application": settings.app.name,
        "version": settings.app.version,
        "environment": settings.environment,
        "status": "running",
    }
