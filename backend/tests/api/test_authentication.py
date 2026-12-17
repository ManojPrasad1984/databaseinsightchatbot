import asyncio
from unittest.mock import MagicMock, patch
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.api.authentication import decode_entra_token, get_current_user
from app.core.settings import get_settings
from app.infrastructure.database.models import User


class FakeSession:
    def __init__(self, user):
        self.user = user
        self.statement = None
        self.statements = []
        self.parameters = []
        self.info = {}

    async def execute(self, statement, *args, **kwargs):
        self.statement = statement
        self.statements.append(statement)
        self.parameters.append(args or kwargs)
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.user
        return result


def test_entra_token_validation_checks_issuer_audience_and_required_scope():
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value.key = "public-key"
    expected_claims = {
        "tid": "tenant-id",
        "oid": "object-id",
        "scp": "databaseinsight.read profile",
    }

    with (
        patch("app.api.authentication._get_jwk_client", return_value=jwks),
        patch("app.api.authentication.jwt.decode", return_value=expected_claims) as decode,
    ):
        claims = decode_entra_token(
            "signed-token",
            "tenant-id",
            "api-client-id",
            "databaseinsight.read",
        )

    assert claims is expected_claims
    assert decode.call_args.kwargs["algorithms"] == ["RS256"]
    assert decode.call_args.kwargs["audience"] == "api-client-id"
    assert decode.call_args.kwargs["issuer"] == (
        "https://login.microsoftonline.com/tenant-id/v2.0"
    )


def test_entra_token_rejects_missing_scope():
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value.key = "public-key"
    claims = {"tid": "tenant-id", "oid": "object-id", "scp": "profile"}

    with (
        patch("app.api.authentication._get_jwk_client", return_value=jwks),
        patch("app.api.authentication.jwt.decode", return_value=claims),
        pytest.raises(jwt.InvalidTokenError, match="scope"),
    ):
        decode_entra_token(
            "signed-token", "tenant-id", "api-client-id", "databaseinsight.read"
        )


def test_local_auth_requires_a_valid_user_id_and_active_database_user():
    user_id = uuid4()
    user = User(id=user_id, tenant_id=uuid4(), identity_provider="local", is_active=True)
    session = FakeSession(user)

    actual_user = asyncio.run(
        get_current_user(
            credentials=None,
            dev_user_id=str(user_id),
            session=session,
        )
    )

    assert actual_user is user
    assert session.info["tenant_id"] == user.tenant_id
    assert "app.identity_lookup" in str(session.statements[0])
    assert "users.id" in str(session.statements[-2])
    assert "tenants.is_active IS true" in str(session.statements[-2])
    assert "app.tenant_id" in str(session.statements[-1])
    assert session.parameters[-1][0]["tenant_id"] == str(user.tenant_id)


def test_local_auth_rejects_malformed_or_missing_dev_identity():
    async def run():
        session = FakeSession(None)
        with patch("app.api.authentication.get_settings", return_value=get_settings("local")):
            with pytest.raises(HTTPException) as malformed:
                await get_current_user(None, "not-a-uuid", session)
            assert malformed.value.status_code == 401

            with pytest.raises(HTTPException) as missing:
                await get_current_user(None, None, session)
            assert missing.value.status_code == 401

    asyncio.run(run())


def test_entra_identity_is_resolved_within_the_token_tenant(monkeypatch):
    tenant_id = str(uuid4())
    object_id = str(uuid4())
    settings = get_settings("production")
    monkeypatch.setenv(settings.identity.tenant_id_env, tenant_id)
    monkeypatch.setenv(settings.identity.audience_env, "api-client-id")
    user = User(
        id=uuid4(),
        tenant_id=uuid4(),
        identity_provider="entra",
        identity_subject=object_id,
        is_active=True,
    )
    session = FakeSession(user)
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="signed-token")

    async def run():
        with (
            patch("app.api.authentication.get_settings", return_value=settings),
            patch(
                "app.api.authentication.decode_entra_token",
                return_value={"tid": tenant_id, "oid": object_id},
            ),
        ):
            actual_user = await get_current_user(credentials, None, session)
        return actual_user

    assert asyncio.run(run()) is user
    statement = str(session.statements[-2])
    assert "users.identity_subject" in statement
    assert "tenants.identity_tenant_id" in statement
    assert "users.is_active IS true" in statement
    assert "app.identity_lookup" in str(session.statements[0])
    assert "app.tenant_id" in str(session.statements[-1])
    assert session.parameters[-1][0]["tenant_id"] == str(user.tenant_id)
