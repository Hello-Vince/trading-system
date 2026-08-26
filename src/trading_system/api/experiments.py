from __future__ import annotations

import asyncio
import uuid
from datetime import date
from typing import Literal, cast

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
from trading_system.api.schemas import (
    DateWindow,
    ExperimentCandidateResponse,
    ExperimentDetailResponse,
    ExperimentFoldCandidateResponse,
    ExperimentFoldResponse,
    ExperimentRequest,
    ExperimentResponse,
    JobAccepted,
)
from trading_system.application.repositories import create_experiment_and_job
from trading_system.domain.experiments import iter_walk_forward_folds
from trading_system.domain.strategies import candidate_count
from trading_system.infrastructure.models import (
    Backtest,
    Dataset,
    Experiment,
    ExperimentCandidate,
    ExperimentFold,
    ExperimentFoldCandidate,
)
from trading_system.worker.contracts import JobWorkflowInput
from trading_system.worker.workflows import ExperimentWorkflow

router = APIRouter(prefix="/experiments", tags=["experiments"])
FIXED_ARTIFACTS = {
    "summary.json": "application/json",
    "candidates.parquet": "application/vnd.apache.parquet",
    "manifest.json": "application/json",
}
WALK_FORWARD_ARTIFACTS = {
    "summary.json": "application/json",
    "folds.parquet": "application/vnd.apache.parquet",
    "out_of_sample_equity.parquet": "application/vnd.apache.parquet",
    "manifest.json": "application/json",
}


def experiment_artifacts(value: Experiment) -> list[str]:
    if value.state != "ready":
        return []
    if value.validation_mode == "walk_forward":
        return list(WALK_FORWARD_ARTIFACTS)
    return list(FIXED_ARTIFACTS)


def experiment_response(value: Experiment) -> ExperimentResponse:
    grid = dict(value.parameter_grid)
    fold_count = None
    if value.validation_mode == "walk_forward" and value.validation_config is not None:
        validation = value.validation_config
        start = validation["start_date"]
        end = validation["end_date"]
        if isinstance(start, str):
            start = date.fromisoformat(start)
        if isinstance(end, str):
            end = date.fromisoformat(end)
        fold_count = len(
            iter_walk_forward_folds(
                start_date=start,
                end_date=end,
                initial_training_years=int(validation["initial_training_years"]),
                test_years=int(validation["test_years"]),
                step_years=int(validation["step_years"]),
            )
        )
    training_window = None
    test_window = None
    if (
        value.training_start is not None
        and value.training_end is not None
        and value.test_start is not None
        and value.test_end is not None
    ):
        training_window = DateWindow(
            start_date=value.training_start, end_date=value.training_end
        )
        test_window = DateWindow(start_date=value.test_start, end_date=value.test_end)
    return ExperimentResponse(
        id=value.id,
        dataset_id=value.dataset_id,
        state=value.state,
        strategy=value.strategy_name,
        parameter_grid=grid,
        validation_mode=cast(Literal["fixed", "walk_forward"], value.validation_mode),
        validation=value.validation_config,
        training_window=training_window,
        test_window=test_window,
        selection_metric=value.selection_metric,
        configuration=value.configuration,
        candidate_count=candidate_count(value.strategy_name, grid),
        fold_count=fold_count,
        winner_training_backtest_id=value.winner_training_backtest_id,
        winner_test_backtest_id=value.winner_test_backtest_id,
        summary=value.summary,
        artifacts=experiment_artifacts(value),
        created_at=value.created_at,
    )


async def owned_experiment(
    session: SessionDep, owner_id: uuid.UUID, experiment_id: uuid.UUID
) -> Experiment:
    value = await session.scalar(
        select(Experiment).where(
            Experiment.id == experiment_id, Experiment.owner_id == owner_id
        )
    )
    if value is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Experiment not found")
    return value


@router.post("", response_model=JobAccepted, status_code=202)
async def create_experiment(
    payload: ExperimentRequest,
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
    if "SPY" not in dataset.symbols:
        raise HTTPException(status.HTTP_409_CONFLICT, "Dataset does not contain SPY")
    if payload.validation is not None:
        requested_start = payload.validation.start_date
        requested_end = payload.validation.end_date
    else:
        assert payload.training_window is not None
        assert payload.test_window is not None
        requested_start = payload.training_window.start_date
        requested_end = payload.test_window.end_date
    if (
        dataset.start_date is None
        or dataset.end_date is None
        or requested_start < dataset.start_date
        or requested_end > dataset.end_date
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Experiment windows exceed the dataset range"
        )

    request = payload.model_dump(mode="json")
    configuration = {
        "initial_cash": payload.initial_cash,
        "commission_bps": payload.commission_bps,
        "slippage_bps": payload.slippage_bps,
    }
    if payload.validation is not None:
        validation_mode = "walk_forward"
        validation_config = payload.validation.model_dump(mode="json")
        training_start = None
        training_end = None
        test_start = None
        test_end = None
    else:
        assert payload.training_window is not None
        assert payload.test_window is not None
        validation_mode = "fixed"
        validation_config = None
        training_start = payload.training_window.start_date
        training_end = payload.training_window.end_date
        test_start = payload.test_window.start_date
        test_end = payload.test_window.end_date
    try:
        experiment, job, created = await create_experiment_and_job(
            session,
            owner_id=user.id,
            dataset=dataset,
            strategy_name=payload.strategy,
            parameter_grid=payload.parameter_grid,
            validation_mode=validation_mode,
            validation_config=validation_config,
            training_start=training_start,
            training_end=training_end,
            test_start=test_start,
            test_end=test_end,
            selection_metric=payload.selection_metric,
            configuration=configuration,
            payload=request,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id), workflow_id=job.workflow_id, resource_id=str(experiment.id)
    )
    if created:
        await temporal.start_workflow(
            ExperimentWorkflow.run,
            JobWorkflowInput(job_id=str(job.id), resource_id=str(experiment.id)),
            id=job.workflow_id,
            task_queue=settings.temporal_task_queue,
        )
    return JobAccepted(
        resource_id=experiment.id,
        job_id=job.id,
        state=job.state,
        status_url=f"/api/v1/jobs/{job.id}",
    )


@router.get("", response_model=list[ExperimentResponse])
async def list_experiments(
    user: CurrentUser,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[ExperimentResponse]:
    values = (
        await session.scalars(
            select(Experiment)
            .where(Experiment.owner_id == user.id)
            .order_by(Experiment.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [experiment_response(value) for value in values]


@router.get("/{experiment_id}", response_model=ExperimentDetailResponse)
async def get_experiment(
    experiment_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> ExperimentDetailResponse:
    value = await owned_experiment(session, user.id, experiment_id)
    candidates: list[ExperimentCandidateResponse] = []
    folds: list[ExperimentFoldResponse] = []
    if value.validation_mode == "fixed":
        rows = (
            await session.execute(
                select(ExperimentCandidate, Backtest)
                .join(Backtest, Backtest.id == ExperimentCandidate.training_backtest_id)
                .where(ExperimentCandidate.experiment_id == value.id)
                .order_by(ExperimentCandidate.ordinal)
            )
        ).all()
        for candidate, training_backtest in rows:
            test_backtest = (
                await session.get(Backtest, candidate.test_backtest_id)
                if candidate.test_backtest_id
                else None
            )
            candidates.append(
                ExperimentCandidateResponse(
                    parameters=candidate.parameters,
                    training_rank=candidate.training_rank,
                    selected=candidate.selected,
                    training_backtest_id=candidate.training_backtest_id,
                    training_metrics=training_backtest.metrics,
                    test_backtest_id=candidate.test_backtest_id,
                    test_metrics=test_backtest.metrics if test_backtest else None,
                )
            )
    else:
        fold_rows = (
            await session.scalars(
                select(ExperimentFold)
                .where(ExperimentFold.experiment_id == value.id)
                .order_by(ExperimentFold.fold_number)
            )
        ).all()
        for fold in fold_rows:
            candidate_rows = (
                await session.execute(
                    select(ExperimentFoldCandidate, Backtest)
                    .join(
                        Backtest,
                        Backtest.id == ExperimentFoldCandidate.training_backtest_id,
                    )
                    .where(
                        ExperimentFoldCandidate.experiment_id == value.id,
                        ExperimentFoldCandidate.fold_number == fold.fold_number,
                    )
                    .order_by(ExperimentFoldCandidate.ordinal)
                )
            ).all()
            fold_candidates: list[ExperimentFoldCandidateResponse] = []
            winner_training_metrics = None
            test_metrics = None
            for candidate, training_backtest in candidate_rows:
                fold_candidates.append(
                    ExperimentFoldCandidateResponse(
                        ordinal=candidate.ordinal,
                        parameters=candidate.parameters,
                        training_rank=candidate.training_rank,
                        selected=candidate.selected,
                        training_backtest_id=candidate.training_backtest_id,
                        training_metrics=training_backtest.metrics,
                    )
                )
                if candidate.selected:
                    winner_training_metrics = training_backtest.metrics
            if fold.winner_test_backtest_id is not None:
                test_backtest = await session.get(
                    Backtest, fold.winner_test_backtest_id
                )
                if test_backtest is not None:
                    test_metrics = test_backtest.metrics
            folds.append(
                ExperimentFoldResponse(
                    fold_number=fold.fold_number,
                    training_window=DateWindow(
                        start_date=fold.requested_train_start,
                        end_date=fold.requested_train_end,
                    ),
                    test_window=DateWindow(
                        start_date=fold.requested_test_start,
                        end_date=fold.requested_test_end,
                    ),
                    resolved_training_window={
                        "requested_start": fold.requested_train_start.isoformat(),
                        "requested_end": fold.requested_train_end.isoformat(),
                        "first_session": fold.resolved_train_start.isoformat(),
                        "last_session": fold.resolved_train_end.isoformat(),
                        "session_count": fold.train_session_count,
                    },
                    resolved_test_window={
                        "requested_start": fold.requested_test_start.isoformat(),
                        "requested_end": fold.requested_test_end.isoformat(),
                        "first_session": fold.resolved_test_start.isoformat(),
                        "last_session": fold.resolved_test_end.isoformat(),
                        "session_count": fold.test_session_count,
                    },
                    candidates=fold_candidates,
                    selected_parameters=fold.selected_parameters,
                    winner_training_backtest_id=fold.winner_training_backtest_id,
                    winner_test_backtest_id=fold.winner_test_backtest_id,
                    training_metrics=winner_training_metrics,
                    test_metrics=test_metrics,
                )
            )
    return ExperimentDetailResponse(
        **experiment_response(value).model_dump(),
        candidates=candidates,
        folds=folds,
    )


@router.get("/{experiment_id}/artifacts/{filename}")
async def download_artifact(
    experiment_id: uuid.UUID,
    filename: str,
    user: CurrentUser,
    session: SessionDep,
    store: StoreDep,
) -> StreamingResponse:
    value = await owned_experiment(session, user.id, experiment_id)
    artifacts = (
        WALK_FORWARD_ARTIFACTS
        if value.validation_mode == "walk_forward"
        else FIXED_ARTIFACTS
    )
    content_type = artifacts.get(filename)
    if content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    if value.state != "ready" or value.object_prefix is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Experiment not found")
    key = f"{value.object_prefix}/{filename}"
    if not await asyncio.to_thread(store.exists, key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    return StreamingResponse(
        store.iter_bytes(key),
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
