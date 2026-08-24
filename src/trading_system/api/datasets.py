from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Annotated

import structlog
from fastapi import (
    APIRouter,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy import select

from trading_system.api.dependencies import (
    CurrentUser,
    SessionDep,
    SettingsDep,
    StoreDep,
    TemporalDep,
)
from trading_system.api.schemas import (
    AlpacaDatasetRequest,
    DatasetResponse,
    JobAccepted,
)
from trading_system.application.repositories import create_dataset_and_job
from trading_system.infrastructure.models import Dataset
from trading_system.worker.contracts import JobWorkflowInput
from trading_system.worker.workflows import DatasetWorkflow

router = APIRouter(prefix="/datasets", tags=["datasets"])


def dataset_response(dataset: Dataset) -> DatasetResponse:
    return DatasetResponse(
        id=dataset.id,
        source=dataset.source,
        state=dataset.state,
        symbols=dataset.symbols,
        start_date=dataset.start_date,
        end_date=dataset.end_date,
        content_hash=dataset.content_hash,
        manifest=dataset.manifest,
        created_at=dataset.created_at,
    )


async def _start(
    *,
    job_id: uuid.UUID,
    resource_id: uuid.UUID,
    workflow_id: str,
    temporal: TemporalDep,
    settings: SettingsDep,
) -> None:
    await temporal.start_workflow(
        DatasetWorkflow.run,
        JobWorkflowInput(job_id=str(job_id), resource_id=str(resource_id)),
        id=workflow_id,
        task_queue=settings.temporal_task_queue,
    )


@router.post("/alpaca", response_model=JobAccepted, status_code=202)
async def create_alpaca_dataset(
    payload: AlpacaDatasetRequest,
    user: CurrentUser,
    session: SessionDep,
    temporal: TemporalDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobAccepted:
    request = payload.model_dump(mode="json")
    try:
        dataset, job, created = await create_dataset_and_job(
            session,
            owner_id=user.id,
            source="alpaca",
            symbols=payload.symbols,
            start_date=payload.start_date,
            end_date=payload.end_date,
            payload=request,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id), workflow_id=job.workflow_id, resource_id=str(dataset.id)
    )
    if created:
        await _start(
            job_id=job.id,
            resource_id=dataset.id,
            workflow_id=job.workflow_id,
            temporal=temporal,
            settings=settings,
        )
    return JobAccepted(
        resource_id=dataset.id,
        job_id=job.id,
        state=job.state,
        status_url=f"/api/v1/jobs/{job.id}",
    )


@router.post("/import", response_model=JobAccepted, status_code=202)
async def import_dataset(
    user: CurrentUser,
    session: SessionDep,
    temporal: TemporalDep,
    settings: SettingsDep,
    store: StoreDep,
    file: Annotated[UploadFile, File()],
    adjustment: Annotated[str, Form()] = "raw",
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> JobAccepted:
    suffix = Path(file.filename or "").suffix.lower().lstrip(".")
    if suffix not in {"csv", "parquet", "pq"}:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "CSV or Parquet required"
        )
    if adjustment not in {"raw", "split", "dividend", "all"}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid adjustment")
    content = await file.read()
    if not content:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Upload is empty")
    upload_sha256 = __import__("hashlib").sha256(content).hexdigest()
    raw_key = f"owners/{user.id}/uploads/{upload_sha256}.{suffix}"
    payload = {
        "file_type": suffix,
        "adjustment": adjustment,
        "raw_object_key": raw_key,
        "upload_sha256": upload_sha256,
    }
    try:
        dataset, job, created = await create_dataset_and_job(
            session,
            owner_id=user.id,
            source="import",
            symbols=[],
            start_date=None,
            end_date=None,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if created:
        await asyncio.to_thread(
            store.put_bytes,
            raw_key,
            content,
            file.content_type or "application/octet-stream",
        )
    await session.commit()
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id), workflow_id=job.workflow_id, resource_id=str(dataset.id)
    )
    if created:
        await _start(
            job_id=job.id,
            resource_id=dataset.id,
            workflow_id=job.workflow_id,
            temporal=temporal,
            settings=settings,
        )
    return JobAccepted(
        resource_id=dataset.id,
        job_id=job.id,
        state=job.state,
        status_url=f"/api/v1/jobs/{job.id}",
    )


@router.get("", response_model=list[DatasetResponse])
async def list_datasets(
    user: CurrentUser,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[DatasetResponse]:
    values = (
        await session.scalars(
            select(Dataset)
            .where(Dataset.owner_id == user.id)
            .order_by(Dataset.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [dataset_response(value) for value in values]


@router.get("/{dataset_id}", response_model=DatasetResponse)
async def get_dataset(
    dataset_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> DatasetResponse:
    value = await session.scalar(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.owner_id == user.id)
    )
    if value is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Dataset not found")
    return dataset_response(value)
