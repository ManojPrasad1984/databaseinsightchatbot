
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_db_session
from app.core.config_validator import DEPLOYED_ENVIRONMENTS
from app.core.runtime_validation import validate_runtime_configuration
from app.core.settings import get_settings

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("")
async def health_check():
    return {
        "status": "healthy",
        "service": "Database Insight AI",
    }


@router.get("/ready")
async def readiness_check(
    session: AsyncSession = Depends(get_db_session),
):
    settings = get_settings()

    try:
        if settings.environment in DEPLOYED_ENVIRONMENTS:
            try:
                await validate_runtime_configuration(settings)
            except RuntimeError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Production identity, AI, TLS, or source-network configuration is incomplete.",
                ) from exc

        result = await session.execute(text("SELECT 1"))
        result.scalar_one()

        if settings.environment in DEPLOYED_ENVIRONMENTS:
            role_result = await session.execute(
                text(
                    "SELECT rolsuper OR rolbypassrls "
                    "FROM pg_roles WHERE rolname = current_user"
                )
            )
            role_is_privileged = role_result.scalar_one_or_none()
            if role_is_privileged is not False:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Database runtime role does not satisfy tenant isolation requirements.",
                )

        return {
            "status": "ready",
            "service": settings.app.name,
            "version": settings.app.version,
            "environment": settings.environment,
            "database": "connected",
        }

    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection is unavailable.",
        )
