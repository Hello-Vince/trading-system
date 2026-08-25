from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Header, HTTPException, Query, status
from sqlalchemy import select
from starlette.responses import StreamingResponse

from trading_system.api.dependencies import CurrentUser, SessionDep, StoreDep
from trading_system.api.schemas import (
    StrategyReleaseDetailResponse,
    StrategyReleaseRequest,
    StrategyReleaseResponse,
    StrategyReleaseTransitionResponse,
)
from trading_system.application.releases import (
    approve_strategy_release,
    create_strategy_release,
    retire_strategy_release,
)
from trading_system.infrastructure.models import StrategyRelease, StrategyReleaseEvent

router = APIRouter(prefix="/strategy-releases", tags=["strategy-releases"])
ARTIFACTS = {"manifest.json": "application/json"}


def release_artifacts(value: StrategyRelease) -> list[str]:
    if value.object_prefix is None:
        return []
    return list(ARTIFACTS)


def release_response(value: StrategyRelease) -> StrategyReleaseResponse:
    return StrategyReleaseResponse(
        id=value.id,
        state=value.state,
        strategy_name=value.strategy_name,
        strategy_version=value.strategy_version,
        symbol=value.symbol,
        parameters=value.parameters,
        dataset_id=value.dataset_id,
        dataset_content_sha256=value.dataset_content_sha256,
        experiment_id=value.experiment_id,
        fold_number=value.fold_number,
        candidate_ordinal=value.candidate_ordinal,
        training_backtest_id=value.training_backtest_id,
        execution=value.execution,
        software_version=value.software_version,
        paper_deployable=value.state == "approved_for_paper",
        artifacts=release_artifacts(value),
        created_at=value.created_at,
    )


async def owned_release(
    session: SessionDep, owner_id: uuid.UUID, release_id: uuid.UUID
) -> StrategyRelease:
    value = await session.scalar(
        select(StrategyRelease).where(
            StrategyRelease.id == release_id,
            StrategyRelease.owner_id == owner_id,
        )
    )
    if value is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Strategy release not found")
    return value


@router.post("", response_model=StrategyReleaseResponse, status_code=201)
async def create_release(
    payload: StrategyReleaseRequest,
    user: CurrentUser,
    session: SessionDep,
    store: StoreDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> StrategyReleaseResponse:
    request = payload.model_dump(mode="json")
    try:
        release, _created = await create_strategy_release(
            session,
            store,
            owner_id=user.id,
            experiment_id=payload.experiment_id,
            fold_number=payload.fold_number,
            candidate_ordinal=payload.candidate_ordinal,
            payload=request,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return release_response(release)


@router.get("", response_model=list[StrategyReleaseResponse])
async def list_releases(
    user: CurrentUser,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[StrategyReleaseResponse]:
    values = (
        await session.scalars(
            select(StrategyRelease)
            .where(StrategyRelease.owner_id == user.id)
            .order_by(StrategyRelease.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [release_response(value) for value in values]


@router.get("/{release_id}", response_model=StrategyReleaseDetailResponse)
async def get_release(
    release_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> StrategyReleaseDetailResponse:
    value = await owned_release(session, user.id, release_id)
    events = (
        await session.scalars(
            select(StrategyReleaseEvent)
            .where(StrategyReleaseEvent.release_id == value.id)
            .order_by(StrategyReleaseEvent.created_at)
        )
    ).all()
    transitions = [
        StrategyReleaseTransitionResponse(
            from_state=event.from_state,
            to_state=event.to_state,
            action=event.action,
            created_at=event.created_at,
        )
        for event in events
    ]
    return StrategyReleaseDetailResponse(
        **release_response(value).model_dump(),
        transitions=transitions,
    )


@router.post("/{release_id}/approve-for-paper", response_model=StrategyReleaseResponse)
async def approve_release_for_paper(
    release_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> StrategyReleaseResponse:
    try:
        release = await approve_strategy_release(
            session,
            owner_id=user.id,
            release_id=release_id,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return release_response(release)


@router.post("/{release_id}/retire", response_model=StrategyReleaseResponse)
async def retire_release(
    release_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> StrategyReleaseResponse:
    try:
        release = await retire_strategy_release(
            session,
            owner_id=user.id,
            release_id=release_id,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return release_response(release)


@router.get("/{release_id}/artifacts/{filename}")
async def download_artifact(
    release_id: uuid.UUID,
    filename: str,
    user: CurrentUser,
    session: SessionDep,
    store: StoreDep,
) -> StreamingResponse:
    value = await owned_release(session, user.id, release_id)
    content_type = ARTIFACTS.get(filename)
    if content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    if value.object_prefix is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Strategy release not found")
    key = f"{value.object_prefix}/{filename}"
    if not await asyncio.to_thread(store.exists, key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    return StreamingResponse(
        store.iter_bytes(key),
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
