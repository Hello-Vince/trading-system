from __future__ import annotations

import asyncio
import uuid
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from trading_system import __version__
from trading_system.application.artifacts import json_bytes
from trading_system.application.repositories import request_digest
from trading_system.domain.releases import (
    ReleaseAction,
    ReleaseEvidence,
    ReleaseSnapshot,
    ReleaseState,
    build_release_manifest,
    build_snapshot,
    transition,
    validate_approval_evidence,
)
from trading_system.infrastructure.models import (
    Dataset,
    Experiment,
    ExperimentFoldCandidate,
    StrategyRelease,
    StrategyReleaseEvent,
)
from trading_system.infrastructure.storage import S3ArtifactStore


async def find_idempotent_release(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    idempotency_key: str | None,
) -> StrategyRelease | None:
    if idempotency_key is None:
        return None
    return cast(
        StrategyRelease | None,
        await session.scalar(
            select(StrategyRelease).where(
                StrategyRelease.owner_id == owner_id,
                StrategyRelease.idempotency_key == idempotency_key,
            )
        ),
    )


async def load_fold_candidate(
    session: AsyncSession,
    *,
    experiment_id: uuid.UUID,
    fold_number: int,
    candidate_ordinal: int,
) -> ExperimentFoldCandidate | None:
    return cast(
        ExperimentFoldCandidate | None,
        await session.scalar(
            select(ExperimentFoldCandidate).where(
                ExperimentFoldCandidate.experiment_id == experiment_id,
                ExperimentFoldCandidate.fold_number == fold_number,
                ExperimentFoldCandidate.ordinal == candidate_ordinal,
            )
        ),
    )


def snapshot_from_release(release: StrategyRelease) -> ReleaseSnapshot:
    return ReleaseSnapshot(
        strategy_name=release.strategy_name,
        strategy_version=release.strategy_version,
        symbol=release.symbol,
        parameters=dict(release.parameters),
        dataset_id=release.dataset_id,
        dataset_content_sha256=release.dataset_content_sha256,
        experiment_id=release.experiment_id,
        experiment_object_prefix=_experiment_prefix_from_manifest(release),
        fold_number=release.fold_number,
        candidate_ordinal=release.candidate_ordinal,
        training_backtest_id=release.training_backtest_id,
        selected_in_fold=False,
        execution=dict(release.execution),
        software_version=release.software_version,
    )


def _experiment_prefix_from_manifest(release: StrategyRelease) -> str | None:
    if release.object_prefix is None:
        return None
    return f"owners/{release.owner_id}/experiments/{release.experiment_id}"


async def load_release_evidence(
    session: AsyncSession,
    *,
    experiment: Experiment,
    dataset: Dataset,
    fold_number: int,
    candidate_ordinal: int,
) -> tuple[ReleaseEvidence, ExperimentFoldCandidate]:
    candidate = await load_fold_candidate(
        session,
        experiment_id=experiment.id,
        fold_number=fold_number,
        candidate_ordinal=candidate_ordinal,
    )
    if candidate is None:
        raise ValueError("experiment candidate evidence is missing")
    evidence = ReleaseEvidence(
        experiment_state=experiment.state,
        validation_mode=experiment.validation_mode,
        strategy_name=experiment.strategy_name,
        configuration=experiment.configuration,
        dataset_content_sha256=dataset.content_hash,
        experiment_object_prefix=experiment.object_prefix,
        parameters=candidate.parameters,
        training_backtest_id=candidate.training_backtest_id,
        selected_in_fold=candidate.selected,
    )
    return evidence, candidate


async def create_strategy_release(
    session: AsyncSession,
    store: S3ArtifactStore,
    *,
    owner_id: uuid.UUID,
    experiment_id: uuid.UUID,
    fold_number: int,
    candidate_ordinal: int,
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[StrategyRelease, bool]:
    digest = request_digest(payload)
    existing = await find_idempotent_release(
        session, owner_id=owner_id, idempotency_key=idempotency_key
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise ValueError("idempotency key already used with a different payload")
        return existing, False

    experiment = cast(
        Experiment | None,
        await session.scalar(
            select(Experiment)
            .where(
                Experiment.id == experiment_id,
                Experiment.owner_id == owner_id,
            )
            .with_for_update()
        ),
    )
    if experiment is None:
        raise LookupError("experiment not found")
    dataset = await session.get(Dataset, experiment.dataset_id)
    if dataset is None:
        raise ValueError("experiment dataset is missing")

    evidence, candidate = await load_release_evidence(
        session,
        experiment=experiment,
        dataset=dataset,
        fold_number=fold_number,
        candidate_ordinal=candidate_ordinal,
    )
    snapshot = build_snapshot(
        evidence=evidence,
        dataset_id=dataset.id,
        experiment_id=experiment.id,
        fold_number=fold_number,
        candidate_ordinal=candidate_ordinal,
        software_version=__version__,
    )

    release_id = uuid.uuid4()
    release = StrategyRelease(
        id=release_id,
        owner_id=owner_id,
        state="draft",
        strategy_name=snapshot.strategy_name,
        strategy_version=snapshot.strategy_version,
        symbol=snapshot.symbol,
        parameters=snapshot.parameters,
        dataset_id=snapshot.dataset_id,
        dataset_content_sha256=snapshot.dataset_content_sha256,
        experiment_id=snapshot.experiment_id,
        fold_number=snapshot.fold_number,
        candidate_ordinal=snapshot.candidate_ordinal,
        training_backtest_id=snapshot.training_backtest_id,
        execution=snapshot.execution,
        software_version=snapshot.software_version,
        object_prefix=None,
        idempotency_key=idempotency_key,
        request_hash=digest,
    )
    event = StrategyReleaseEvent(
        id=uuid.uuid4(),
        release_id=release_id,
        from_state=None,
        to_state="draft",
        action="create",
        actor_id=owner_id,
        request_hash=digest,
        idempotency_key=idempotency_key,
    )
    session.add_all([release, event])
    await session.flush()

    prefix = f"owners/{owner_id}/releases/{release_id}"
    manifest_snapshot = ReleaseSnapshot(
        strategy_name=snapshot.strategy_name,
        strategy_version=snapshot.strategy_version,
        symbol=snapshot.symbol,
        parameters=snapshot.parameters,
        dataset_id=snapshot.dataset_id,
        dataset_content_sha256=snapshot.dataset_content_sha256,
        experiment_id=snapshot.experiment_id,
        experiment_object_prefix=snapshot.experiment_object_prefix,
        fold_number=snapshot.fold_number,
        candidate_ordinal=snapshot.candidate_ordinal,
        training_backtest_id=snapshot.training_backtest_id,
        selected_in_fold=candidate.selected,
        execution=snapshot.execution,
        software_version=snapshot.software_version,
    )
    manifest = build_release_manifest(manifest_snapshot)
    await asyncio.to_thread(
        store.put_bytes,
        f"{prefix}/manifest.json",
        json_bytes(manifest),
        "application/json",
    )
    release.object_prefix = prefix
    await session.flush()
    return release, True


async def _transition_release(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    release_id: uuid.UUID,
    action: ReleaseAction,
    idempotency_key: str | None,
    verify_evidence: bool,
) -> StrategyRelease:
    payload = {"release_id": str(release_id), "action": action}
    digest = request_digest(payload)

    release = cast(
        StrategyRelease | None,
        await session.scalar(
            select(StrategyRelease)
            .where(
                StrategyRelease.id == release_id,
                StrategyRelease.owner_id == owner_id,
            )
            .with_for_update()
        ),
    )
    if release is None:
        raise LookupError("strategy release not found")

    current = cast(ReleaseState, release.state)
    try:
        next_state = transition(current, action)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc

    if next_state is None:
        return release

    if verify_evidence:
        experiment = await session.get(Experiment, release.experiment_id)
        if experiment is None:
            raise ValueError("supporting experiment is missing")
        dataset = await session.get(Dataset, release.dataset_id)
        if dataset is None:
            raise ValueError("supporting dataset is missing")
        live_evidence, _ = await load_release_evidence(
            session,
            experiment=experiment,
            dataset=dataset,
            fold_number=release.fold_number,
            candidate_ordinal=release.candidate_ordinal,
        )
        validate_approval_evidence(snapshot_from_release(release), live_evidence)

    existing_event = await session.scalar(
        select(StrategyReleaseEvent).where(
            StrategyReleaseEvent.release_id == release.id,
            StrategyReleaseEvent.to_state == next_state,
        )
    )
    if existing_event is not None:
        release.state = next_state
        return release

    release.state = next_state
    event = StrategyReleaseEvent(
        id=uuid.uuid4(),
        release_id=release.id,
        from_state=current,
        to_state=next_state,
        action=action,
        actor_id=owner_id,
        request_hash=digest,
        idempotency_key=idempotency_key,
    )
    session.add(event)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.refresh(release)
        if release.state != next_state:
            raise ValueError(
                f"invalid transition from {release.state} via {action}"
            ) from exc
    return release


async def approve_strategy_release(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    release_id: uuid.UUID,
    idempotency_key: str | None,
) -> StrategyRelease:
    try:
        return await _transition_release(
            session,
            owner_id=owner_id,
            release_id=release_id,
            action="approve_for_paper",
            idempotency_key=idempotency_key,
            verify_evidence=True,
        )
    except LookupError as exc:
        raise LookupError(str(exc)) from exc


async def retire_strategy_release(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    release_id: uuid.UUID,
    idempotency_key: str | None,
) -> StrategyRelease:
    try:
        return await _transition_release(
            session,
            owner_id=owner_id,
            release_id=release_id,
            action="retire",
            idempotency_key=idempotency_key,
            verify_evidence=False,
        )
    except LookupError as exc:
        raise LookupError(str(exc)) from exc
