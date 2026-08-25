from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from trading_system.infrastructure.models import (
    Backtest,
    Dataset,
    Experiment,
    ExperimentCandidate,
    ExperimentFold,
    ExperimentFoldCandidate,
    Job,
    RefreshToken,
    User,
)
from trading_system.infrastructure.security import hash_refresh_token

TERMINAL_JOB_STATES = {"succeeded", "failed", "cancelled"}


def request_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


async def user_count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count(User.id))) or 0)


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    return cast(
        User | None,
        await session.scalar(select(User).where(User.email == email.lower())),
    )


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await session.get(User, user_id)


async def create_user(session: AsyncSession, *, email: str, password_hash: str) -> User:
    user = User(id=uuid.uuid4(), email=email.lower(), password_hash=password_hash)
    session.add(user)
    await session.flush()
    return user


async def create_refresh_token(
    session: AsyncSession, *, user_id: uuid.UUID, raw_token: str, days: int
) -> RefreshToken:
    token = RefreshToken(
        id=uuid.uuid4(),
        user_id=user_id,
        token_hash=hash_refresh_token(raw_token),
        expires_at=datetime.now(UTC) + timedelta(days=days),
        revoked_at=None,
    )
    session.add(token)
    await session.flush()
    return token


async def get_active_refresh_token(
    session: AsyncSession, raw_token: str
) -> RefreshToken | None:
    token = await session.scalar(
        select(RefreshToken)
        .where(
            RefreshToken.token_hash == hash_refresh_token(raw_token),
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    return token


async def revoke_refresh_token(session: AsyncSession, raw_token: str) -> bool:
    result = cast(
        CursorResult[Any],
        await session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.token_hash == hash_refresh_token(raw_token),
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
        ),
    )
    return bool(result.rowcount)


async def find_idempotent_job(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    kind: str,
    idempotency_key: str | None,
) -> Job | None:
    if idempotency_key is None:
        return None
    return cast(
        Job | None,
        await session.scalar(
            select(Job).where(
                Job.owner_id == owner_id,
                Job.kind == kind,
                Job.idempotency_key == idempotency_key,
            )
        ),
    )


async def create_dataset_and_job(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    source: str,
    symbols: list[str],
    start_date: Any,
    end_date: Any,
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[Dataset, Job, bool]:
    digest = request_digest(payload)
    existing_job = await find_idempotent_job(
        session,
        owner_id=owner_id,
        kind="dataset",
        idempotency_key=idempotency_key,
    )
    if existing_job:
        if existing_job.request_hash != digest:
            raise ValueError("idempotency key already used with a different payload")
        dataset = await session.get(Dataset, existing_job.resource_id)
        if dataset is None:
            raise RuntimeError("idempotent dataset resource is missing")
        return dataset, existing_job, False

    dataset = Dataset(
        id=uuid.uuid4(),
        owner_id=owner_id,
        source=source,
        state="pending",
        symbols=symbols,
        start_date=start_date,
        end_date=end_date,
        object_prefix=None,
        content_hash=None,
        manifest=None,
    )
    job_id = uuid.uuid4()
    job = Job(
        id=job_id,
        owner_id=owner_id,
        kind="dataset",
        state="queued",
        stage="queued",
        workflow_id=f"dataset-{job_id}",
        resource_id=dataset.id,
        request_payload=payload,
        request_hash=digest,
        idempotency_key=idempotency_key,
        error_code=None,
        error_message=None,
    )
    session.add_all([dataset, job])
    await session.flush()
    return dataset, job, True


async def create_backtest_and_job(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    dataset: Dataset,
    strategy_name: str,
    strategy_parameters: dict[str, Any],
    configuration: dict[str, Any],
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[Backtest, Job, bool]:
    digest = request_digest(payload)
    existing_job = await find_idempotent_job(
        session,
        owner_id=owner_id,
        kind="backtest",
        idempotency_key=idempotency_key,
    )
    if existing_job:
        if existing_job.request_hash != digest:
            raise ValueError("idempotency key already used with a different payload")
        backtest = await session.get(Backtest, existing_job.resource_id)
        if backtest is None:
            raise RuntimeError("idempotent backtest resource is missing")
        return backtest, existing_job, False

    backtest = Backtest(
        id=uuid.uuid4(),
        owner_id=owner_id,
        dataset_id=dataset.id,
        state="pending",
        strategy_name=strategy_name,
        strategy_parameters=strategy_parameters,
        configuration=configuration,
        metrics=None,
        object_prefix=None,
    )
    job_id = uuid.uuid4()
    job = Job(
        id=job_id,
        owner_id=owner_id,
        kind="backtest",
        state="queued",
        stage="queued",
        workflow_id=f"backtest-{job_id}",
        resource_id=backtest.id,
        request_payload=payload,
        request_hash=digest,
        idempotency_key=idempotency_key,
        error_code=None,
        error_message=None,
    )
    session.add_all([backtest, job])
    await session.flush()
    return backtest, job, True


async def create_experiment_and_job(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    dataset: Dataset,
    strategy_name: str,
    parameter_grid: dict[str, Any],
    validation_mode: str,
    validation_config: dict[str, Any] | None,
    training_start: date | None,
    training_end: date | None,
    test_start: date | None,
    test_end: date | None,
    selection_metric: str,
    configuration: dict[str, Any],
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[Experiment, Job, bool]:
    digest = request_digest(payload)
    existing_job = await find_idempotent_job(
        session,
        owner_id=owner_id,
        kind="experiment",
        idempotency_key=idempotency_key,
    )
    if existing_job:
        if existing_job.request_hash != digest:
            raise ValueError("idempotency key already used with a different payload")
        experiment = await session.get(Experiment, existing_job.resource_id)
        if experiment is None:
            raise RuntimeError("idempotent experiment resource is missing")
        return experiment, existing_job, False

    experiment = Experiment(
        id=uuid.uuid4(),
        owner_id=owner_id,
        dataset_id=dataset.id,
        state="pending",
        strategy_name=strategy_name,
        parameter_grid=parameter_grid,
        validation_mode=validation_mode,
        training_start=training_start,
        training_end=training_end,
        test_start=test_start,
        test_end=test_end,
        selection_metric=selection_metric,
        configuration=configuration,
        summary=None,
        object_prefix=None,
        winner_training_backtest_id=None,
        winner_test_backtest_id=None,
    )
    if validation_config is not None:
        experiment.validation_config = validation_config
    job_id = uuid.uuid4()
    job = Job(
        id=job_id,
        owner_id=owner_id,
        kind="experiment",
        state="queued",
        stage="queued",
        workflow_id=f"experiment-{job_id}",
        resource_id=experiment.id,
        request_payload=payload,
        request_hash=digest,
        idempotency_key=idempotency_key,
        error_code=None,
        error_message=None,
    )
    session.add_all([experiment, job])
    await session.flush()
    return experiment, job, True


async def experiment_component_backtest_ids(
    session: AsyncSession, experiment_id: uuid.UUID
) -> list[uuid.UUID]:
    experiment = await session.get(Experiment, experiment_id)
    if experiment is None:
        return []
    if experiment.validation_mode == "fixed":
        candidates = (
            await session.scalars(
                select(ExperimentCandidate).where(
                    ExperimentCandidate.experiment_id == experiment_id
                )
            )
        ).all()
        backtest_ids = [candidate.training_backtest_id for candidate in candidates]
        backtest_ids.extend(
            candidate.test_backtest_id
            for candidate in candidates
            if candidate.test_backtest_id is not None
        )
        return backtest_ids
    fold_candidates = (
        await session.scalars(
            select(ExperimentFoldCandidate).where(
                ExperimentFoldCandidate.experiment_id == experiment_id
            )
        )
    ).all()
    backtest_ids = [candidate.training_backtest_id for candidate in fold_candidates]
    folds = (
        await session.scalars(
            select(ExperimentFold).where(ExperimentFold.experiment_id == experiment_id)
        )
    ).all()
    backtest_ids.extend(
        fold.winner_test_backtest_id
        for fold in folds
        if fold.winner_test_backtest_id is not None
    )
    return backtest_ids


async def set_job_state(
    session: AsyncSession,
    job_id: uuid.UUID,
    *,
    state: str,
    stage: str,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.state.not_in(TERMINAL_JOB_STATES))
        .values(
            state=state,
            stage=stage,
            error_code=error_code,
            error_message=error_message,
            updated_at=datetime.now(UTC),
        )
    )
