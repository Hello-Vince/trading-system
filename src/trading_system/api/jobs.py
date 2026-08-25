from __future__ import annotations

import uuid

import structlog
from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select, update
from temporalio.client import WorkflowExecutionStatus

from trading_system.api.dependencies import CurrentUser, SessionDep, TemporalDep
from trading_system.api.schemas import JobResponse
from trading_system.application.repositories import set_job_state
from trading_system.infrastructure.models import (
    Backtest,
    Experiment,
    ExperimentCandidate,
    Job,
)

router = APIRouter(prefix="/jobs", tags=["jobs"])


def to_response(job: Job) -> JobResponse:
    return JobResponse(
        id=job.id,
        resource_id=job.resource_id,
        kind=job.kind,
        state=job.state,
        stage=job.stage,
        error_code=job.error_code,
        error_message=job.error_message,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


async def owned_job(session: SessionDep, owner_id: uuid.UUID, job_id: uuid.UUID) -> Job:
    job = await session.scalar(
        select(Job).where(Job.id == job_id, Job.owner_id == owner_id)
    )
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return job


async def reconcile(job: Job, session: SessionDep, temporal: TemporalDep) -> Job:
    if job.state in {"succeeded", "failed", "cancelled"}:
        return job
    try:
        description = await temporal.get_workflow_handle(job.workflow_id).describe()
    except Exception:
        return job
    mapping = {
        WorkflowExecutionStatus.COMPLETED: ("succeeded", "completed"),
        WorkflowExecutionStatus.FAILED: ("failed", "failed"),
        WorkflowExecutionStatus.CANCELED: ("cancelled", "cancelled"),
        WorkflowExecutionStatus.TERMINATED: ("cancelled", "terminated"),
        WorkflowExecutionStatus.TIMED_OUT: ("failed", "timed_out"),
    }
    mapped = mapping.get(description.status) if description.status is not None else None
    if mapped:
        await set_job_state(session, job.id, state=mapped[0], stage=mapped[1])
        await session.commit()
        await session.refresh(job)
    return job


@router.get("", response_model=list[JobResponse])
async def list_jobs(
    user: CurrentUser,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[JobResponse]:
    jobs = (
        await session.scalars(
            select(Job)
            .where(Job.owner_id == user.id)
            .order_by(Job.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [to_response(job) for job in jobs]


@router.get("/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    temporal: TemporalDep,
) -> JobResponse:
    job = await owned_job(session, user.id, job_id)
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id),
        workflow_id=job.workflow_id,
        resource_id=str(job.resource_id),
    )
    return to_response(await reconcile(job, session, temporal))


@router.post("/{job_id}/cancel", response_model=JobResponse)
async def cancel_job(
    job_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    temporal: TemporalDep,
) -> JobResponse:
    job = await owned_job(session, user.id, job_id)
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id),
        workflow_id=job.workflow_id,
        resource_id=str(job.resource_id),
    )
    if job.state in {"succeeded", "failed", "cancelled"}:
        raise HTTPException(status.HTTP_409_CONFLICT, "Job is already terminal")
    await temporal.get_workflow_handle(job.workflow_id).cancel()
    await set_job_state(session, job.id, state="cancelled", stage="cancelled")
    if job.kind == "experiment":
        experiment = await session.get(Experiment, job.resource_id)
        if experiment is not None and experiment.state != "ready":
            experiment.state = "cancelled"
        candidates = (
            await session.scalars(
                select(ExperimentCandidate).where(
                    ExperimentCandidate.experiment_id == job.resource_id
                )
            )
        ).all()
        backtest_ids = [candidate.training_backtest_id for candidate in candidates]
        backtest_ids.extend(
            candidate.test_backtest_id
            for candidate in candidates
            if candidate.test_backtest_id is not None
        )
        if backtest_ids:
            await session.execute(
                update(Backtest)
                .where(
                    Backtest.id.in_(backtest_ids),
                    Backtest.state.not_in({"ready", "failed", "cancelled"}),
                )
                .values(state="cancelled")
            )
            await session.execute(
                update(Job)
                .where(
                    Job.kind == "backtest",
                    Job.resource_id.in_(backtest_ids),
                    Job.state.not_in({"succeeded", "failed", "cancelled"}),
                )
                .values(state="cancelled", stage="cancelled")
            )
    await session.commit()
    await session.refresh(job)
    return to_response(job)
