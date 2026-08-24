from __future__ import annotations

import asyncio
import uuid

import structlog
from fastapi import APIRouter, Header, HTTPException, Query, status
from sqlalchemy import select
from starlette.responses import StreamingResponse

from trading_system.api.dependencies import (
    CurrentUser,
    SessionDep,
    SettingsDep,
    StoreDep,
    TemporalDep,
)
from trading_system.api.schemas import BacktestRequest, BacktestResponse, JobAccepted
from trading_system.application.repositories import create_backtest_and_job
from trading_system.infrastructure.models import Backtest, Dataset
from trading_system.worker.contracts import JobWorkflowInput
from trading_system.worker.workflows import BacktestWorkflow

router = APIRouter(prefix="/backtests", tags=["backtests"])
ARTIFACTS = {
    "equity_curve.parquet": "application/vnd.apache.parquet",
    "positions.parquet": "application/vnd.apache.parquet",
    "trades.parquet": "application/vnd.apache.parquet",
    "summary.json": "application/json",
    "manifest.json": "application/json",
}


def backtest_response(value: Backtest) -> BacktestResponse:
    return BacktestResponse(
        id=value.id,
        dataset_id=value.dataset_id,
        state=value.state,
        strategy_name=value.strategy_name,
        strategy_parameters=value.strategy_parameters,
        configuration=value.configuration,
        metrics=value.metrics,
        artifacts=list(ARTIFACTS) if value.state == "ready" else [],
        created_at=value.created_at,
    )


@router.post("", response_model=JobAccepted, status_code=202)
async def create_backtest(
    payload: BacktestRequest,
    user: CurrentUser,
    session: SessionDep,
    temporal: TemporalDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobAccepted:
    dataset = await session.scalar(
        select(Dataset).where(
            Dataset.id == payload.dataset_id,
            Dataset.owner_id == user.id,
            Dataset.state == "ready",
        )
    )
    if dataset is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Dataset is not ready")
    request = payload.model_dump(mode="json")
    parameters = payload.parameters.model_dump(mode="json")
    configuration = {
        "initial_cash": payload.initial_cash,
        "commission_bps": payload.commission_bps,
        "slippage_bps": payload.slippage_bps,
    }
    try:
        backtest, job, created = await create_backtest_and_job(
            session,
            owner_id=user.id,
            dataset=dataset,
            strategy_name=payload.strategy,
            strategy_parameters=parameters,
            configuration=configuration,
            payload=request,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id), workflow_id=job.workflow_id, resource_id=str(backtest.id)
    )
    if created:
        await temporal.start_workflow(
            BacktestWorkflow.run,
            JobWorkflowInput(job_id=str(job.id), resource_id=str(backtest.id)),
            id=job.workflow_id,
            task_queue=settings.temporal_task_queue,
        )
    return JobAccepted(
        resource_id=backtest.id,
        job_id=job.id,
        state=job.state,
        status_url=f"/api/v1/jobs/{job.id}",
    )


@router.get("", response_model=list[BacktestResponse])
async def list_backtests(
    user: CurrentUser,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[BacktestResponse]:
    values = (
        await session.scalars(
            select(Backtest)
            .where(Backtest.owner_id == user.id)
            .order_by(Backtest.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [backtest_response(value) for value in values]


@router.get("/{backtest_id}", response_model=BacktestResponse)
async def get_backtest(
    backtest_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> BacktestResponse:
    value = await session.scalar(
        select(Backtest).where(Backtest.id == backtest_id, Backtest.owner_id == user.id)
    )
    if value is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Backtest not found")
    return backtest_response(value)


@router.get("/{backtest_id}/artifacts/{filename}")
async def download_artifact(
    backtest_id: uuid.UUID,
    filename: str,
    user: CurrentUser,
    session: SessionDep,
    store: StoreDep,
) -> StreamingResponse:
    content_type = ARTIFACTS.get(filename)
    if content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    value = await session.scalar(
        select(Backtest).where(
            Backtest.id == backtest_id,
            Backtest.owner_id == user.id,
            Backtest.state == "ready",
        )
    )
    if value is None or value.object_prefix is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Backtest not found")
    key = f"{value.object_prefix}/{filename}"
    if not await asyncio.to_thread(store.exists, key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    try:
        content = store.iter_bytes(key)
    except Exception as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found") from exc
    return StreamingResponse(
        content=content,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
