from __future__ import annotations

import hmac
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, status
from sqlalchemy.exc import IntegrityError

from trading_system.api.dependencies import CurrentUser, SessionDep, SettingsDep
from trading_system.api.schemas import (
    BootstrapRequest,
    LoginRequest,
    RefreshRequest,
    TokenResponse,
    UserResponse,
)
from trading_system.application.repositories import (
    create_refresh_token,
    create_user,
    get_active_refresh_token,
    get_user_by_email,
    revoke_refresh_token,
    user_count,
)
from trading_system.infrastructure.security import (
    create_access_token,
    hash_password,
    new_refresh_token,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


async def _issue_tokens(
    session: SessionDep, settings: SettingsDep, user_id: uuid.UUID
) -> TokenResponse:
    raw_refresh = new_refresh_token()
    await create_refresh_token(
        session,
        user_id=user_id,
        raw_token=raw_refresh,
        days=settings.jwt_refresh_days,
    )
    access = create_access_token(
        user_id, settings.jwt_secret.get_secret_value(), settings.jwt_access_minutes
    )
    return TokenResponse(
        access_token=access,
        refresh_token=raw_refresh,
        expires_in=settings.jwt_access_minutes * 60,
    )


@router.post("/bootstrap", response_model=TokenResponse, status_code=201)
async def bootstrap(
    payload: BootstrapRequest,
    session: SessionDep,
    settings: SettingsDep,
    x_bootstrap_token: str = Header(alias="X-Bootstrap-Token"),
) -> TokenResponse:
    if not hmac.compare_digest(
        x_bootstrap_token, settings.bootstrap_token.get_secret_value()
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid bootstrap token")
    if await user_count(session):
        raise HTTPException(status.HTTP_409_CONFLICT, "Owner already exists")
    user = await create_user(
        session, email=str(payload.email), password_hash=hash_password(payload.password)
    )
    response = await _issue_tokens(session, settings, user.id)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Owner already exists") from exc
    return response


@router.post("/token", response_model=TokenResponse)
async def login(
    payload: LoginRequest, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    user = await get_user_by_email(session, str(payload.email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    response = await _issue_tokens(session, settings, user.id)
    await session.commit()
    return response


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    payload: RefreshRequest, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    stored = await get_active_refresh_token(session, payload.refresh_token)
    if stored is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    stored.revoked_at = datetime.now(UTC)
    response = await _issue_tokens(session, settings, stored.user_id)
    await session.commit()
    return response


@router.post("/logout", status_code=204)
async def logout(payload: RefreshRequest, session: SessionDep) -> None:
    await revoke_refresh_token(session, payload.refresh_token)
    await session.commit()


@router.get("/me", response_model=UserResponse)
async def me(user: CurrentUser) -> UserResponse:
    return UserResponse(id=user.id, email=user.email)
