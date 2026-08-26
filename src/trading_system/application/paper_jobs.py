from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from trading_system.application.repositories import find_idempotent_job, request_digest
from trading_system.infrastructure.models import Job


async def create_paper_decision_job(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    workflow_id: str,
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[Job, bool]:
    digest = request_digest(payload)
    existing_job = await find_idempotent_job(
        session,
        owner_id=owner_id,
        kind="paper_decision",
        idempotency_key=idempotency_key,
    )
    if existing_job is not None:
        if existing_job.request_hash != digest:
            raise ValueError("idempotency key already used with a different payload")
        return existing_job, False

    job_id = uuid.uuid4()
    job = Job(
        id=job_id,
        owner_id=owner_id,
        kind="paper_decision",
        state="queued",
        stage="queued",
        workflow_id=workflow_id,
        resource_id=deployment_id,
        request_payload=payload,
        request_hash=digest,
        idempotency_key=idempotency_key,
        error_code=None,
        error_message=None,
    )
    session.add(job)
    await session.flush()
    return job, True


def paper_decision_payload(
    *,
    deployment_id: uuid.UUID,
    execution_session: date,
    trigger: str,
) -> dict[str, Any]:
    return {
        "deployment_id": str(deployment_id),
        "execution_session": execution_session.isoformat(),
        "trigger": trigger,
    }
