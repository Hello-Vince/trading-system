from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Literal, cast

from fastapi import APIRouter, Header, HTTPException, status
from sqlalchemy import select

from trading_system.api.dependencies import (
    BrokerDep,
    CurrentUser,
    SessionDep,
    SettingsDep,
)
from trading_system.api.paper_deployments import owned_deployment
from trading_system.api.schemas import (
    EmergencyFlattenConfirmRequest,
    EmergencyFlattenConfirmResponse,
    EmergencyFlattenPreviewResponse,
    KillSwitchResponse,
    RiskEvaluationResponse,
    RiskEvaluationRuleResponse,
    RiskPolicyLimitsRequest,
    RiskPolicyResponse,
)
from trading_system.application.risk import (
    confirm_emergency_flatten,
    create_risk_policy_version,
    disengage_kill_switch,
    engage_kill_switch,
    preview_emergency_flatten,
)
from trading_system.domain.risk import RiskPolicySnapshot
from trading_system.infrastructure.models import (
    EmergencyFlattenPreview,
    KillSwitch,
    RiskEvaluation,
    RiskEvaluationRule,
    RiskPolicy,
)

router = APIRouter(tags=["risk"])


def _decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def policy_response(value: RiskPolicy) -> RiskPolicyResponse:
    return RiskPolicyResponse(
        id=value.id,
        deployment_id=value.deployment_id,
        version=value.version,
        max_position_notional=_decimal(value.max_position_notional),
        max_order_notional=_decimal(value.max_order_notional),
        max_pct_account_equity=_decimal(value.max_pct_account_equity),
        max_daily_turnover=_decimal(value.max_daily_turnover),
        max_bar_age_sessions=value.max_bar_age_sessions,
        created_at=value.created_at,
    )


def evaluation_response(
    evaluation: RiskEvaluation, rules: list[RiskEvaluationRule]
) -> RiskEvaluationResponse:
    return RiskEvaluationResponse(
        id=evaluation.id,
        deployment_id=evaluation.deployment_id,
        policy_id=evaluation.policy_id,
        decision_id=evaluation.decision_id,
        purpose=cast(
            Literal["paper_submit", "emergency_flatten"],
            evaluation.purpose,
        ),
        authorized=evaluation.authorized,
        kill_switch_engaged=evaluation.kill_switch_engaged,
        rules=[
            RiskEvaluationRuleResponse(
                rule_name=rule.rule_name,
                passed=rule.passed,
                message=rule.message,
            )
            for rule in rules
        ],
        created_at=evaluation.created_at,
    )


def flatten_preview_response(
    preview: EmergencyFlattenPreview,
) -> EmergencyFlattenPreviewResponse:
    return EmergencyFlattenPreviewResponse(
        id=preview.id,
        deployment_id=preview.deployment_id,
        symbol=preview.symbol,
        order_side="sell",
        order_qty=_decimal(preview.order_qty),
        sizing_price=_decimal(preview.sizing_price),
        position_hash=preview.position_hash,
        state=cast(
            Literal["previewed", "confirmed", "expired", "failed"],
            preview.state,
        ),
        expires_at=preview.expires_at,
        created_at=preview.created_at,
    )


@router.get("/kill-switch", response_model=KillSwitchResponse)
async def get_kill_switch(session: SessionDep) -> KillSwitchResponse:
    kill_switch = await session.get(KillSwitch, 1)
    if kill_switch is None:
        return KillSwitchResponse(engaged=True, updated_at=None)
    return KillSwitchResponse(
        engaged=kill_switch.engaged,
        updated_at=kill_switch.updated_at,
    )


@router.post("/kill-switch/engage", response_model=KillSwitchResponse)
async def engage(
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> KillSwitchResponse:
    try:
        kill_switch = await engage_kill_switch(
            session,
            gateway,
            actor_id=user.id,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return KillSwitchResponse(
        engaged=kill_switch.engaged,
        updated_at=kill_switch.updated_at,
    )


@router.post("/kill-switch/disengage", response_model=KillSwitchResponse)
async def disengage(
    user: CurrentUser,
    session: SessionDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> KillSwitchResponse:
    kill_switch = await disengage_kill_switch(
        session,
        actor_id=user.id,
        idempotency_key=idempotency_key,
    )
    await session.commit()
    return KillSwitchResponse(
        engaged=kill_switch.engaged,
        updated_at=kill_switch.updated_at,
    )


@router.get(
    "/paper-deployments/{deployment_id}/risk-policy",
    response_model=RiskPolicyResponse,
)
async def get_risk_policy(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
) -> RiskPolicyResponse:
    deployment = await owned_deployment(session, user.id, deployment_id)
    if deployment.risk_policy_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Risk policy not found")
    policy = await session.get(RiskPolicy, deployment.risk_policy_id)
    if policy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Risk policy not found")
    return policy_response(policy)


@router.post(
    "/paper-deployments/{deployment_id}/risk-policy",
    response_model=RiskPolicyResponse,
    status_code=201,
)
async def create_risk_policy(
    deployment_id: uuid.UUID,
    payload: RiskPolicyLimitsRequest,
    user: CurrentUser,
    session: SessionDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> RiskPolicyResponse:
    snapshot = RiskPolicySnapshot(
        max_position_notional=payload.max_position_notional,
        max_order_notional=payload.max_order_notional,
        max_pct_account_equity=payload.max_pct_account_equity,
        max_daily_turnover=payload.max_daily_turnover,
        max_bar_age_sessions=payload.max_bar_age_sessions,
    )
    try:
        policy = await create_risk_policy_version(
            session,
            owner_id=user.id,
            deployment_id=deployment_id,
            snapshot=snapshot,
            idempotency_key=idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return policy_response(policy)


@router.get(
    "/paper-deployments/{deployment_id}/risk-evaluations",
    response_model=list[RiskEvaluationResponse],
)
async def list_risk_evaluations(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
) -> list[RiskEvaluationResponse]:
    await owned_deployment(session, user.id, deployment_id)
    evaluations = list(
        (
            await session.scalars(
                select(RiskEvaluation)
                .where(RiskEvaluation.deployment_id == deployment_id)
                .order_by(RiskEvaluation.created_at.desc())
            )
        ).all()
    )
    responses: list[RiskEvaluationResponse] = []
    for evaluation in evaluations:
        rules = list(
            (
                await session.scalars(
                    select(RiskEvaluationRule).where(
                        RiskEvaluationRule.evaluation_id == evaluation.id
                    )
                )
            ).all()
        )
        responses.append(evaluation_response(evaluation, rules))
    return responses


@router.get(
    "/paper-deployments/{deployment_id}/risk-evaluations/{evaluation_id}",
    response_model=RiskEvaluationResponse,
)
async def get_risk_evaluation(
    deployment_id: uuid.UUID,
    evaluation_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
) -> RiskEvaluationResponse:
    await owned_deployment(session, user.id, deployment_id)
    evaluation = await session.scalar(
        select(RiskEvaluation).where(
            RiskEvaluation.id == evaluation_id,
            RiskEvaluation.deployment_id == deployment_id,
        )
    )
    if evaluation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Risk evaluation not found")
    rules = list(
        (
            await session.scalars(
                select(RiskEvaluationRule).where(
                    RiskEvaluationRule.evaluation_id == evaluation.id
                )
            )
        ).all()
    )
    return evaluation_response(evaluation, rules)


@router.post(
    "/paper-deployments/{deployment_id}/emergency-flatten/preview",
    response_model=EmergencyFlattenPreviewResponse,
    status_code=201,
)
async def flatten_preview(
    deployment_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> EmergencyFlattenPreviewResponse:
    try:
        preview = await preview_emergency_flatten(
            session,
            gateway,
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
    return flatten_preview_response(preview)


@router.post(
    "/paper-deployments/{deployment_id}/emergency-flatten/confirm",
    response_model=EmergencyFlattenConfirmResponse,
)
async def flatten_confirm(
    deployment_id: uuid.UUID,
    payload: EmergencyFlattenConfirmRequest,
    user: CurrentUser,
    session: SessionDep,
    gateway: BrokerDep,
    settings: SettingsDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> EmergencyFlattenConfirmResponse:
    from trading_system.api.paper_deployments import broker_order_response

    try:
        record = await confirm_emergency_flatten(
            session,
            gateway,
            settings,
            owner_id=user.id,
            deployment_id=deployment_id,
            preview_id=payload.preview_id,
            confirmation=payload.confirmation,
            idempotency_key=idempotency_key,
        )
        preview = await session.get(EmergencyFlattenPreview, payload.preview_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    assert preview is not None
    return EmergencyFlattenConfirmResponse(
        preview=flatten_preview_response(preview),
        broker_order=broker_order_response(record),
    )
