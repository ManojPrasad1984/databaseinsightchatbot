"""Fail-closed development and Microsoft Entra bearer authentication."""

import os
from functools import lru_cache
from typing import Any
from uuid import UUID

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWKClientError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_db_session
from app.core.settings import get_settings
from app.infrastructure.database.models import Tenant, User

_bearer_scheme = HTTPBearer(auto_error=False)


@lru_cache(maxsize=16)
def _get_jwk_client(tenant_id: str) -> PyJWKClient:
    return PyJWKClient(
        f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys",
        timeout=5,
        cache_jwk_set=True,
        lifespan=3600,
    )


def decode_entra_token(
    token: str,
    tenant_id: str,
    audience: str,
    required_scope: str,
) -> dict[str, Any]:
    """Validate Entra signature, issuer, audience, time claims, tenant, and scope."""

    issuer = f"https://login.microsoftonline.com/{tenant_id}/v2.0"
    signing_key = _get_jwk_client(tenant_id).get_signing_key_from_jwt(token).key
    claims = jwt.decode(
        token,
        signing_key,
        algorithms=["RS256"],
        audience=audience,
        issuer=issuer,
        options={"require": ["exp", "iat", "aud", "iss", "tid", "oid", "scp"]},
        leeway=60,
    )
    if claims.get("tid", "").casefold() != tenant_id.casefold():
        raise jwt.InvalidTokenError("Tenant claim mismatch.")
    if required_scope not in str(claims.get("scp", "")).split():
        raise jwt.InvalidTokenError("Required scope is missing.")
    return claims


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid authentication is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    dev_user_id: str | None = Header(default=None, alias="X-Dev-User-ID"),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Resolve an active local or Entra identity to one active tenant user."""

    settings = get_settings()
    if settings.identity.provider == "development":
        if (
            settings.environment != "local"
            or not settings.security.allow_development_identity
            or not dev_user_id
        ):
            raise _unauthorized()
        try:
            user_id = UUID(dev_user_id)
        except ValueError as exc:
            raise _unauthorized() from exc
        statement = (
            select(User)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(
                User.id == user_id,
                User.identity_provider == "local",
                User.is_active.is_(True),
                Tenant.is_active.is_(True),
            )
        )
    else:
        if credentials is None or credentials.scheme.casefold() != "bearer":
            raise _unauthorized()
        tenant_id = os.getenv(settings.identity.tenant_id_env)
        audience = os.getenv(settings.identity.audience_env)
        if not tenant_id or not audience:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Identity provider configuration is incomplete.",
            )
        try:
            claims = decode_entra_token(
                credentials.credentials,
                tenant_id,
                audience,
                settings.identity.required_scope,
            )
        except PyJWKClientConnectionError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Identity verification is temporarily unavailable.",
            ) from exc
        except (PyJWKClientError, jwt.InvalidTokenError) as exc:
            raise _unauthorized() from exc
        statement = (
            select(User)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(
                User.identity_provider == "entra",
                User.identity_subject == str(claims["oid"]),
                Tenant.identity_tenant_id == str(claims["tid"]).casefold(),
                User.is_active.is_(True),
                Tenant.is_active.is_(True),
            )
        )

    # Identity resolution happens before the tenant is known. The database
    # policy grants this narrow lookup only for the auth query transaction.
    await session.execute(text("SELECT set_config('app.identity_lookup', 'on', true)"))
    user = (await session.execute(statement)).scalar_one_or_none()
    if user is None:
        raise _unauthorized()
    authenticated_tenant = session.info.get("tenant_id")
    if authenticated_tenant is not None and authenticated_tenant != user.tenant_id:
        raise _unauthorized()
    session.info["tenant_id"] = user.tenant_id
    await session.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.identity_lookup', 'off', true)"
        ),
        {"tenant_id": str(user.tenant_id)},
    )
    return user


async def require_tenant_admin(
    user: User = Depends(get_current_user),
) -> User:
    """Allow tenant configuration only to explicitly provisioned admins."""

    if not user.is_tenant_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant administrator access is required.",
        )
    return user
