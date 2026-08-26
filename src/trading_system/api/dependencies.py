from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, cast

import structlog
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client

from trading_system.config import Settings
from trading_system.domain.broker import BrokerGateway
from trading_system.infrastructure.database import Database
from trading_system.infrastructure.models import User
from trading_system.infrastructure.security import InvalidToken, decode_access_token
from trading_system.infrastructure.storage import S3ArtifactStore

bearer = HTTPBearer(auto_error=False)


def settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def artifact_store(request: Request) -> S3ArtifactStore:
    return cast(S3ArtifactStore, request.app.state.artifact_store)


def broker_gateway(request: Request) -> BrokerGateway:
    return cast(BrokerGateway, request.app.state.broker_gateway)


def temporal_client(request: Request) -> Client:
    return cast(Client, request.app.state.temporal_client)


async def session(
    db: Annotated[Database, Depends(database)],
) -> AsyncIterator[AsyncSession]:
    async with db.sessions() as value:
        yield value


async def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    app_settings: Annotated[Settings, Depends(settings)],
    db_session: Annotated[AsyncSession, Depends(session)],
) -> User:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bearer token is required")
    try:
        claims = decode_access_token(
            credentials.credentials, app_settings.jwt_secret.get_secret_value()
        )
    except InvalidToken as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    user = await db_session.get(User, uuid.UUID(str(claims.user_id)))
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    structlog.contextvars.bind_contextvars(owner_id=str(user.id))
    return user


SessionDep = Annotated[AsyncSession, Depends(session)]
SettingsDep = Annotated[Settings, Depends(settings)]
StoreDep = Annotated[S3ArtifactStore, Depends(artifact_store)]
BrokerDep = Annotated[BrokerGateway, Depends(broker_gateway)]
TemporalDep = Annotated[Client, Depends(temporal_client)]
CurrentUser = Annotated[User, Depends(current_user)]
