from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import suppress
from datetime import date
from decimal import Decimal
from typing import Literal, cast

import structlog
from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from temporalio.exceptions import WorkflowAlreadyStartedError

from trading_system.api.dependencies import (
    BrokerDep,
    CurrentUser,
    SessionDep,
    SettingsDep,
    StoreDep,
    TemporalDep,
)
from trading_system.api.schemas import (
    BrokerOrderRecordResponse,
    JobAccepted,
    OrderIntentResponse,
    PaperDeploymentCreateRequest,
    PaperDeploymentDetailResponse,
    PaperDeploymentResponse,
    PaperDeploymentSubmitRequest,
    PaperDeploymentSubmitResponse,
    TradingDecisionResponse,
)
from trading_system.application.paper_daily import (
    activate_paper_deployment,
    list_trading_decisions,
    pause_paper_deployment,
    resolve_paper_session_wait,
)
from trading_system.application.paper_jobs import (
    create_paper_decision_job,
    paper_decision_payload,
)
from trading_system.application.paper_trading import (
    create_paper_deployment,
    preview_trading_decision,
    reconcile_paper_deployment,
    submit_trading_decision,
)
from trading_system.domain.paper_session import paper_decision_workflow_id
from trading_system.infrastructure.models import (
    BrokerOrderRecord,
    OrderIntent,
    PaperDeployment,
    TradingDecision,
)
from trading_system.worker.contracts import PaperDecisionWorkflowInput
from trading_system.worker.workflows import PaperDailyDecisionWorkflow

router = APIRouter(prefix="/paper-deployments", tags=["paper-deployments"])

DECISION_ARTIFACTS = {
    "manifest.json": "application/json",
    "bars.parquet": "application/parquet",
}


def _decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def decision_response(value: TradingDecision) -> TradingDecisionResponse:
    return TradingDecisionResponse(
        id=value.id,
        deployment_id=value.deployment_id,
        as_of_session=value.as_of_session,
        dataset_content_sha256=value.dataset_content_sha256,
        signal_long=value.signal_long,
        observed_qty=_decimal(value.observed_qty),
        target_qty=_decimal(value.target_qty),
        delta_qty=_decimal(value.delta_qty),
        sizing_price=_decimal(value.sizing_price),
        order_side=cast(Literal["buy", "sell"] | None, value.order_side),
        order_qty=_decimal(value.order_qty) if value.order_qty is not None else None,
        outcome=cast(
            Literal["previewed", "no_trade", "submitted", "blocked"],
            value.outcome,
        ),
        block_reason=value.block_reason,
        trigger=cast(Literal["scheduled", "manual"], value.trigger),
        no_trade_reason=value.no_trade_reason,
        software_version=value.software_version,
        created_at=value.created_at,
    )


def intent_response(value: OrderIntent) -> OrderIntentResponse:
    return OrderIntentResponse(
        id=value.id,
        decision_id=value.decision_id,
        client_order_id=value.client_order_id,
        state=cast(Literal["pending", "submitted", "unknown"], value.state),
        side=cast(Literal["buy", "sell"], value.side),
        qty=_decimal(value.qty),
        created_at=value.created_at,
        updated_at=value.updated_at,
    )


def broker_order_response(value: BrokerOrderRecord) -> BrokerOrderRecordResponse:
    return BrokerOrderRecordResponse(
        id=value.id,
        intent_id=value.intent_id,
        client_order_id=value.client_order_id,
        broker_order_id=value.broker_order_id,
        status=cast(
            Literal[
                "submitted",
                "partially_filled",
                "filled",
                "rejected",
                "cancelled",
                "unknown",
            ],
            value.status,
        ),
        filled_qty=_decimal(value.filled_qty),
        filled_avg_price=(
            _decimal(value.filled_avg_price)
            if value.filled_avg_price is not None
            else None
        ),
        created_at=value.created_at,
        updated_at=value.updated_at,
    )


def deployment_response(value: PaperDeployment) -> PaperDeploymentResponse:
    return PaperDeploymentResponse(
        id=value.id,
        release_id=value.release_id,
        risk_policy_id=value.risk_policy_id,
        state=cast(Literal["paused", "active"], value.state),
        symbol=value.symbol,
        expected_qty=_decimal(value.expected_qty),
        reconciliation_status=cast(
            Literal["clean", "unresolved_order", "position_drift"],
            value.reconciliation_status,
        ),
        last_reconciled_at=value.last_reconciled_at,
        created_at=value.created_at,
        updated_at=value.updated_at,
    )


async def owned_deployment(
    session: SessionDep, owner_id: uuid.UUID, deployment_id: uuid.UUID
) -> PaperDeployment:
    value = await session.scalar(
        select(PaperDeployment).where(
            PaperDeployment.id == deployment_id,
            PaperDeployment.owner_id == owner_id,
        )
    )
    if value is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paper deployment not found")
    return value


@router.post("", response_model=PaperDeploymentResponse, status_code=201)
async def create_deployment(
    payload: PaperDeploymentCreateRequest,
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PaperDeploymentResponse:
    request = payload.model_dump(mode="json")
    try:
        deployment, _created = await create_paper_deployment(
            session,
            gateway,
            settings,
            owner_id=user.id,
            release_id=payload.release_id,
            payload=request,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return deployment_response(deployment)


@router.get("", response_model=list[PaperDeploymentResponse])
async def list_deployments(
    user: CurrentUser,
    session: SessionDep,
) -> list[PaperDeploymentResponse]:
    values = (
        await session.scalars(
            select(PaperDeployment)
            .where(PaperDeployment.owner_id == user.id)
            .order_by(PaperDeployment.created_at.desc())
        )
    ).all()
    return [deployment_response(value) for value in values]


@router.get("/{deployment_id}", response_model=PaperDeploymentDetailResponse)
async def get_deployment(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
) -> PaperDeploymentDetailResponse:
    deployment = await owned_deployment(session, user.id, deployment_id)
    latest_decision = await session.scalar(
        select(TradingDecision)
        .where(TradingDecision.deployment_id == deployment.id)
        .order_by(TradingDecision.created_at.desc())
        .limit(1)
    )
    latest_order = await session.scalar(
        select(BrokerOrderRecord)
        .join(OrderIntent, OrderIntent.id == BrokerOrderRecord.intent_id)
        .join(TradingDecision, TradingDecision.id == OrderIntent.decision_id)
        .where(TradingDecision.deployment_id == deployment.id)
        .order_by(BrokerOrderRecord.created_at.desc())
        .limit(1)
    )
    return PaperDeploymentDetailResponse(
        **deployment_response(deployment).model_dump(),
        latest_decision=(
            decision_response(latest_decision) if latest_decision is not None else None
        ),
        latest_order=(
            broker_order_response(latest_order) if latest_order is not None else None
        ),
    )


@router.post("/{deployment_id}/activate", response_model=PaperDeploymentResponse)
async def activate_deployment(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PaperDeploymentResponse:
    try:
        deployment = await activate_paper_deployment(
            session,
            settings,
            owner_id=user.id,
            deployment_id=deployment_id,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return deployment_response(deployment)


@router.post("/{deployment_id}/pause", response_model=PaperDeploymentResponse)
async def pause_deployment(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PaperDeploymentResponse:
    try:
        deployment = await pause_paper_deployment(
            session,
            settings,
            owner_id=user.id,
            deployment_id=deployment_id,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return deployment_response(deployment)


@router.post("/{deployment_id}/run-now", response_model=JobAccepted, status_code=202)
async def run_now(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    temporal: TemporalDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JobAccepted:
    if settings.trading_mode == "disabled":
        raise HTTPException(status.HTTP_409_CONFLICT, "trading is disabled")
    await owned_deployment(session, user.id, deployment_id)
    wait_info = await resolve_paper_session_wait(gateway)
    execution_session = date.fromisoformat(wait_info["execution_session"])
    workflow_id = paper_decision_workflow_id(str(deployment_id), execution_session)
    payload = paper_decision_payload(
        deployment_id=deployment_id,
        execution_session=execution_session,
        trigger="manual",
    )
    try:
        job, created = await create_paper_decision_job(
            session,
            owner_id=user.id,
            deployment_id=deployment_id,
            workflow_id=workflow_id,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    structlog.contextvars.bind_contextvars(
        job_id=str(job.id),
        workflow_id=workflow_id,
        resource_id=str(deployment_id),
    )
    if created:
        with suppress(WorkflowAlreadyStartedError):
            await temporal.start_workflow(
                PaperDailyDecisionWorkflow.run,
                PaperDecisionWorkflowInput(
                    deployment_id=str(deployment_id),
                    trigger="manual",
                    execution_session=execution_session.isoformat(),
                    job_id=str(job.id),
                    workflow_id=workflow_id,
                ),
                id=workflow_id,
                task_queue=settings.temporal_task_queue,
            )
    return JobAccepted(
        resource_id=deployment_id,
        job_id=job.id,
        state=job.state,
        status_url=f"/api/v1/jobs/{job.id}",
    )


@router.get("/{deployment_id}/decisions", response_model=list[TradingDecisionResponse])
async def list_decisions(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    outcome: str | None = Query(default=None),
    no_trade_reason: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[TradingDecisionResponse]:
    try:
        decisions = await list_trading_decisions(
            session,
            owner_id=user.id,
            deployment_id=deployment_id,
            outcome=outcome,
            no_trade_reason=no_trade_reason,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return [decision_response(value) for value in decisions]


@router.post("/{deployment_id}/preview", response_model=TradingDecisionResponse)
async def preview_decision(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    store: StoreDep,
    gateway: BrokerDep,
    settings: SettingsDep,
) -> TradingDecisionResponse:
    try:
        decision = await preview_trading_decision(
            session,
            store,
            gateway,
            settings,
            owner_id=user.id,
            deployment_id=deployment_id,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return decision_response(decision)


@router.get(
    "/{deployment_id}/decisions/{decision_id}",
    response_model=TradingDecisionResponse,
)
async def get_decision(
    deployment_id: uuid.UUID,
    decision_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
) -> TradingDecisionResponse:
    await owned_deployment(session, user.id, deployment_id)
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == decision_id,
            TradingDecision.deployment_id == deployment_id,
        )
    )
    if decision is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trading decision not found")
    return decision_response(decision)


@router.get("/{deployment_id}/decisions/{decision_id}/artifacts/{filename}")
async def download_decision_artifact(
    deployment_id: uuid.UUID,
    decision_id: uuid.UUID,
    filename: str,
    user: CurrentUser,
    session: SessionDep,
    store: StoreDep,
) -> StreamingResponse:
    await owned_deployment(session, user.id, deployment_id)
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == decision_id,
            TradingDecision.deployment_id == deployment_id,
        )
    )
    if decision is None or decision.object_prefix is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")
    content_type = DECISION_ARTIFACTS.get(filename)
    if content_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown artifact")
    key = f"{decision.object_prefix}/{filename}"
    if not store.exists(key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Artifact not found")

    def iterator() -> Iterator[bytes]:
        yield from store.iter_bytes(key)

    return StreamingResponse(iterator(), media_type=content_type)


@router.post("/{deployment_id}/submit", response_model=PaperDeploymentSubmitResponse)
async def submit_decision(
    deployment_id: uuid.UUID,
    payload: PaperDeploymentSubmitRequest,
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PaperDeploymentSubmitResponse:
    request = payload.model_dump(mode="json")
    try:
        decision, intent, broker_order = await submit_trading_decision(
            session,
            gateway,
            settings,
            owner_id=user.id,
            deployment_id=deployment_id,
            decision_id=payload.decision_id,
            payload=request,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    deployment = await owned_deployment(session, user.id, deployment_id)
    await session.commit()
    return PaperDeploymentSubmitResponse(
        decision=decision_response(decision),
        intent=intent_response(intent) if intent is not None else None,
        broker_order=(
            broker_order_response(broker_order) if broker_order is not None else None
        ),
        deployment=deployment_response(deployment),
    )


@router.post("/{deployment_id}/reconcile", response_model=PaperDeploymentResponse)
async def reconcile_deployment(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    settings: SettingsDep,
) -> PaperDeploymentResponse:
    try:
        deployment = await reconcile_paper_deployment(
            session,
            gateway,
            settings,
            owner_id=user.id,
            deployment_id=deployment_id,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return deployment_response(deployment)
