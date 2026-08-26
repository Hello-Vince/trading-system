from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from trading_system import __version__
from trading_system.application.observability import emit_operational_alert
from trading_system.application.repositories import request_digest
from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerDisabled,
    BrokerGateway,
    BrokerUnavailable,
    PaperMarketOrderRequest,
)
from trading_system.domain.paper_trading import (
    BrokerOrderStatus,
    apply_fill_to_expected_qty,
    is_terminal_order_status,
    map_provider_order_status,
    spy_position_qty,
)
from trading_system.domain.risk import (
    DEFAULT_RISK_POLICY,
    RiskEvaluationContext,
    RiskEvaluationPurpose,
    RiskPolicySnapshot,
    build_flatten_client_order_id,
    evaluate_risk,
    transition_kill_switch,
)
from trading_system.infrastructure.models import (
    BrokerOrderRecord,
    EmergencyFlattenPreview,
    KillSwitch,
    KillSwitchEvent,
    OrderIntent,
    PaperDeployment,
    PaperDeploymentEvent,
    RiskAuditEvent,
    RiskEvaluation,
    RiskEvaluationRule,
    RiskPolicy,
    TradingDecision,
)

FLATTEN_PREVIEW_TTL = timedelta(minutes=5)
KILL_SWITCH_ID = 1


def _decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def policy_snapshot_from_model(policy: RiskPolicy) -> RiskPolicySnapshot:
    return RiskPolicySnapshot(
        max_position_notional=_decimal(policy.max_position_notional),
        max_order_notional=_decimal(policy.max_order_notional),
        max_pct_account_equity=_decimal(policy.max_pct_account_equity),
        max_daily_turnover=_decimal(policy.max_daily_turnover),
        max_bar_age_sessions=policy.max_bar_age_sessions,
    )


def position_hash(*, symbol: str, qty: Decimal, price: Decimal) -> str:
    payload = f"{symbol.upper()}|{qty}|{price}"
    return hashlib.sha256(payload.encode()).hexdigest()


async def _append_risk_audit(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID,
    action: str,
    detail: dict[str, Any],
    deployment_id: uuid.UUID | None = None,
    evaluation_id: uuid.UUID | None = None,
    flatten_preview_id: uuid.UUID | None = None,
    idempotency_key: str | None = None,
) -> None:
    session.add(
        RiskAuditEvent(
            id=uuid.uuid4(),
            deployment_id=deployment_id,
            evaluation_id=evaluation_id,
            flatten_preview_id=flatten_preview_id,
            actor_id=actor_id,
            action=action,
            detail=detail,
            request_hash=request_digest(detail),
            idempotency_key=idempotency_key,
        )
    )


async def lock_kill_switch(session: AsyncSession) -> KillSwitch:
    kill_switch = cast(
        KillSwitch | None,
        await session.scalar(
            select(KillSwitch).where(KillSwitch.id == KILL_SWITCH_ID).with_for_update()
        ),
    )
    if kill_switch is None:
        kill_switch = KillSwitch(id=KILL_SWITCH_ID, engaged=True)
        session.add(kill_switch)
        await session.flush()
    return kill_switch


async def get_kill_switch_state(session: AsyncSession) -> bool:
    kill_switch = await session.get(KillSwitch, KILL_SWITCH_ID)
    if kill_switch is None:
        return True
    return bool(kill_switch.engaged)


async def create_default_risk_policy(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    snapshot: RiskPolicySnapshot | None = None,
) -> RiskPolicy:
    limits = snapshot or DEFAULT_RISK_POLICY
    payload = {
        "deployment_id": str(deployment_id),
        "version": 1,
        "max_position_notional": str(limits.max_position_notional),
        "max_order_notional": str(limits.max_order_notional),
        "max_pct_account_equity": str(limits.max_pct_account_equity),
        "max_daily_turnover": str(limits.max_daily_turnover),
        "max_bar_age_sessions": limits.max_bar_age_sessions,
    }
    policy = RiskPolicy(
        id=uuid.uuid4(),
        owner_id=owner_id,
        deployment_id=deployment_id,
        version=1,
        max_position_notional=limits.max_position_notional,
        max_order_notional=limits.max_order_notional,
        max_pct_account_equity=limits.max_pct_account_equity,
        max_daily_turnover=limits.max_daily_turnover,
        max_bar_age_sessions=limits.max_bar_age_sessions,
        request_hash=request_digest(payload),
    )
    session.add(policy)
    await session.flush()
    return policy


async def create_risk_policy_version(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    snapshot: RiskPolicySnapshot,
    idempotency_key: str | None,
) -> RiskPolicy:
    from trading_system.application.paper_trading import _load_deployment

    deployment = await _load_deployment(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    if idempotency_key is not None:
        existing = await session.scalar(
            select(RiskPolicy).where(
                RiskPolicy.deployment_id == deployment.id,
                RiskPolicy.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            return existing

    current_version = await session.scalar(
        select(func.max(RiskPolicy.version)).where(
            RiskPolicy.deployment_id == deployment.id
        )
    )
    next_version = int(current_version or 0) + 1
    payload = {
        "deployment_id": str(deployment_id),
        "version": next_version,
        "max_position_notional": str(snapshot.max_position_notional),
        "max_order_notional": str(snapshot.max_order_notional),
        "max_pct_account_equity": str(snapshot.max_pct_account_equity),
        "max_daily_turnover": str(snapshot.max_daily_turnover),
        "max_bar_age_sessions": snapshot.max_bar_age_sessions,
    }
    policy = RiskPolicy(
        id=uuid.uuid4(),
        owner_id=owner_id,
        deployment_id=deployment.id,
        version=next_version,
        max_position_notional=snapshot.max_position_notional,
        max_order_notional=snapshot.max_order_notional,
        max_pct_account_equity=snapshot.max_pct_account_equity,
        max_daily_turnover=snapshot.max_daily_turnover,
        max_bar_age_sessions=snapshot.max_bar_age_sessions,
        request_hash=request_digest(payload),
        idempotency_key=idempotency_key,
    )
    session.add(policy)
    deployment.risk_policy_id = policy.id
    await session.flush()
    return policy


async def load_deployment_policy(
    session: AsyncSession, deployment: PaperDeployment
) -> RiskPolicy:
    if deployment.risk_policy_id is None:
        policy = await create_default_risk_policy(
            session,
            owner_id=deployment.owner_id,
            deployment_id=deployment.id,
        )
        deployment.risk_policy_id = policy.id
        await session.flush()
        return policy
    loaded = await session.get(RiskPolicy, deployment.risk_policy_id)
    if loaded is None:
        raise ValueError("deployment risk policy is missing")
    return loaded


async def evaluate_and_persist(
    session: AsyncSession,
    *,
    deployment: PaperDeployment,
    policy: RiskPolicy,
    purpose: RiskEvaluationPurpose,
    context: RiskEvaluationContext,
    kill_switch_engaged: bool,
    decision_id: uuid.UUID | None = None,
    flatten_preview_id: uuid.UUID | None = None,
) -> RiskEvaluation:
    result = evaluate_risk(policy_snapshot_from_model(policy), context)
    snapshot = {
        "symbol": context.symbol,
        "order_side": context.order_side,
        "order_qty": str(context.order_qty) if context.order_qty is not None else None,
        "sizing_price": str(context.sizing_price),
        "observed_qty": str(context.observed_qty),
        "target_qty": str(context.target_qty),
        "account_equity": (
            str(context.account_equity) if context.account_equity is not None else None
        ),
        "buying_power": (
            str(context.buying_power) if context.buying_power is not None else None
        ),
        "reconciliation_status": context.reconciliation_status,
        "market_open": context.market_open,
        "asset_tradable": context.asset_tradable,
        "as_of_session": context.as_of_session.isoformat(),
        "last_bar_session": (
            context.last_bar_session.isoformat()
            if context.last_bar_session is not None
            else None
        ),
        "broker_available": context.broker_available,
        "software_version": __version__,
    }
    evaluation = RiskEvaluation(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        policy_id=policy.id,
        decision_id=decision_id,
        flatten_preview_id=flatten_preview_id,
        purpose=purpose,
        authorized=result.authorized,
        kill_switch_engaged=kill_switch_engaged,
        input_snapshot=snapshot,
    )
    session.add(evaluation)
    for rule in result.rules:
        session.add(
            RiskEvaluationRule(
                id=uuid.uuid4(),
                evaluation_id=evaluation.id,
                rule_name=rule.name,
                passed=rule.passed,
                message=rule.message,
            )
        )
    await session.flush()
    return evaluation


async def _pause_deployment_internal(
    session: AsyncSession,
    *,
    deployment: PaperDeployment,
    actor_id: uuid.UUID,
    idempotency_key: str | None,
) -> None:
    if deployment.state == "paused":
        return
    deployment.state = "paused"
    session.add(
        PaperDeploymentEvent(
            id=uuid.uuid4(),
            deployment_id=deployment.id,
            from_state="active",
            to_state="paused",
            action="pause",
            actor_id=actor_id,
            request_hash=request_digest(
                {"deployment_id": str(deployment.id), "action": "pause"}
            ),
            idempotency_key=idempotency_key,
        )
    )


async def _cancel_open_system_orders(
    session: AsyncSession,
    gateway: BrokerGateway,
    *,
    deployment_id: uuid.UUID | None,
    actor_id: uuid.UUID,
) -> None:
    query = (
        select(BrokerOrderRecord)
        .join(OrderIntent, OrderIntent.id == BrokerOrderRecord.intent_id)
        .join(TradingDecision, TradingDecision.id == OrderIntent.decision_id)
    )
    if deployment_id is not None:
        query = query.where(TradingDecision.deployment_id == deployment_id)
    records = list((await session.scalars(query)).all())
    for record in records:
        if is_terminal_order_status(cast(BrokerOrderStatus, record.status)):
            continue
        if record.broker_order_id is None:
            continue
        await _append_risk_audit(
            session,
            actor_id=actor_id,
            action="cancel_requested",
            deployment_id=deployment_id,
            detail={
                "broker_order_id": record.broker_order_id,
                "client_order_id": record.client_order_id,
            },
        )
        try:
            await asyncio.to_thread(gateway.cancel_paper_order, record.broker_order_id)
            await _append_risk_audit(
                session,
                actor_id=actor_id,
                action="cancel_result",
                deployment_id=deployment_id,
                detail={
                    "broker_order_id": record.broker_order_id,
                    "result": "requested",
                },
            )
        except (BrokerDisabled, BrokerUnavailable) as exc:
            await _append_risk_audit(
                session,
                actor_id=actor_id,
                action="cancel_result",
                deployment_id=deployment_id,
                detail={
                    "broker_order_id": record.broker_order_id,
                    "result": "failed",
                    "error": str(exc),
                },
            )


async def engage_kill_switch(
    session: AsyncSession,
    gateway: BrokerGateway,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None,
) -> KillSwitch:
    kill_switch = await lock_kill_switch(session)
    if idempotency_key is not None:
        existing = await session.scalar(
            select(KillSwitchEvent).where(
                KillSwitchEvent.idempotency_key == idempotency_key
            )
        )
        if existing is not None:
            return kill_switch

    current_state: Literal["engaged", "disengaged"] = (
        "engaged" if kill_switch.engaged else "disengaged"
    )
    next_state = transition_kill_switch(current_state, "engage")
    engaged_event: KillSwitchEvent | None = None
    if next_state is not None and next_state != current_state:
        kill_switch.engaged = True
        kill_switch.updated_at = datetime.now(UTC)
        engaged_event = KillSwitchEvent(
            id=uuid.uuid4(),
            from_state=current_state,
            to_state=next_state,
            action="engage",
            actor_id=actor_id,
            request_hash=request_digest({"action": "engage"}),
            idempotency_key=idempotency_key,
        )
        session.add(engaged_event)

    active_deployments = list(
        (
            await session.scalars(
                select(PaperDeployment)
                .where(PaperDeployment.state == "active")
                .with_for_update()
            )
        ).all()
    )
    for deployment in active_deployments:
        await _pause_deployment_internal(
            session,
            deployment=deployment,
            actor_id=actor_id,
            idempotency_key=(
                f"{idempotency_key}-pause-{deployment.id}" if idempotency_key else None
            ),
        )

    await _cancel_open_system_orders(
        session, gateway, deployment_id=None, actor_id=actor_id
    )
    if engaged_event is not None:
        await emit_operational_alert(
            session,
            kind="kill_switch_engaged",
            deployment_id=None,
            as_of_session=None,
            extra=str(engaged_event.id),
            detail={"action": "engage"},
        )
    await session.flush()
    return kill_switch


async def disengage_kill_switch(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None,
) -> KillSwitch:
    kill_switch = await lock_kill_switch(session)
    if idempotency_key is not None:
        existing = await session.scalar(
            select(KillSwitchEvent).where(
                KillSwitchEvent.idempotency_key == idempotency_key
            )
        )
        if existing is not None:
            return kill_switch

    current_state: Literal["engaged", "disengaged"] = (
        "engaged" if kill_switch.engaged else "disengaged"
    )
    next_state = transition_kill_switch(current_state, "disengage")
    if next_state is not None:
        kill_switch.engaged = False
        kill_switch.updated_at = datetime.now(UTC)
        session.add(
            KillSwitchEvent(
                id=uuid.uuid4(),
                from_state=current_state,
                to_state=next_state,
                action="disengage",
                actor_id=actor_id,
                request_hash=request_digest({"action": "disengage"}),
                idempotency_key=idempotency_key,
            )
        )
    await session.flush()
    return kill_switch


async def require_risk_authorization_for_submit(
    session: AsyncSession,
    *,
    deployment: PaperDeployment,
    decision: TradingDecision,
    policy: RiskPolicy,
    kill_switch: KillSwitch,
    context: RiskEvaluationContext,
) -> RiskEvaluation:
    if kill_switch.engaged:
        evaluation = await evaluate_and_persist(
            session,
            deployment=deployment,
            policy=policy,
            purpose="paper_submit",
            context=context,
            kill_switch_engaged=True,
            decision_id=decision.id,
        )
        await _append_risk_audit(
            session,
            actor_id=deployment.owner_id,
            action="risk_denied",
            deployment_id=deployment.id,
            evaluation_id=evaluation.id,
            detail={"reason": "kill_switch_engaged"},
        )
        decision.outcome = "blocked"
        decision.block_reason = "kill_switch_engaged"
        decision.no_trade_reason = "kill_switch_engaged"
        await session.flush()
        raise ValueError("kill switch is engaged")

    evaluation = await evaluate_and_persist(
        session,
        deployment=deployment,
        policy=policy,
        purpose="paper_submit",
        context=context,
        kill_switch_engaged=False,
        decision_id=decision.id,
    )
    if not evaluation.authorized:
        failed = [
            rule.rule_name
            for rule in (
                await session.scalars(
                    select(RiskEvaluationRule).where(
                        RiskEvaluationRule.evaluation_id == evaluation.id,
                        RiskEvaluationRule.passed.is_(False),
                    )
                )
            ).all()
        ]
        await _append_risk_audit(
            session,
            actor_id=deployment.owner_id,
            action="risk_denied",
            deployment_id=deployment.id,
            evaluation_id=evaluation.id,
            detail={"failed_rules": failed},
        )
        decision.outcome = "blocked"
        decision.block_reason = "risk_denied"
        decision.no_trade_reason = "risk_denied"
        await session.flush()
        raise ValueError("risk evaluation denied order")
    return evaluation


async def preview_emergency_flatten(
    session: AsyncSession,
    gateway: BrokerGateway,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    idempotency_key: str | None,
) -> EmergencyFlattenPreview:
    from trading_system.application.paper_trading import _load_deployment

    if settings.trading_mode != "paper":
        raise ValueError("emergency flatten requires paper trading mode")

    deployment = await _load_deployment(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    try:
        positions = await asyncio.to_thread(gateway.list_positions)
        await asyncio.to_thread(gateway.get_asset, "SPY")
    except (BrokerDisabled, BrokerUnavailable) as exc:
        raise ValueError("broker is unavailable") from exc

    observed_qty = spy_position_qty(positions)
    if observed_qty <= 0:
        raise ValueError("no SPY position to flatten")

    sizing_price = Decimal("0")
    for position in positions:
        if position.symbol.upper() == "SPY" and position.current_price:
            sizing_price = position.current_price
            break
    if sizing_price <= 0:
        raise ValueError("unable to determine sizing price")

    digest = request_digest(
        {
            "deployment_id": str(deployment_id),
            "order_qty": str(observed_qty),
            "position_hash": position_hash(
                symbol="SPY", qty=observed_qty, price=sizing_price
            ),
        }
    )
    if idempotency_key is not None:
        existing = await session.scalar(
            select(EmergencyFlattenPreview).where(
                EmergencyFlattenPreview.deployment_id == deployment.id,
                EmergencyFlattenPreview.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            return existing

    preview = EmergencyFlattenPreview(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        owner_id=owner_id,
        symbol="SPY",
        order_side="sell",
        order_qty=observed_qty,
        sizing_price=sizing_price,
        position_hash=position_hash(symbol="SPY", qty=observed_qty, price=sizing_price),
        state="previewed",
        expires_at=datetime.now(UTC) + FLATTEN_PREVIEW_TTL,
        request_hash=digest,
        idempotency_key=idempotency_key,
    )
    session.add(preview)
    await _append_risk_audit(
        session,
        actor_id=owner_id,
        action="flatten_previewed",
        deployment_id=deployment.id,
        flatten_preview_id=preview.id,
        detail={
            "order_qty": str(observed_qty),
            "sizing_price": str(sizing_price),
            "expires_at": preview.expires_at.isoformat(),
        },
        idempotency_key=idempotency_key,
    )
    await session.flush()
    return preview


async def confirm_emergency_flatten(
    session: AsyncSession,
    gateway: BrokerGateway,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    preview_id: uuid.UUID,
    confirmation: str,
    idempotency_key: str | None,
) -> BrokerOrderRecord:
    from trading_system.application.paper_trading import (
        _append_order_event,
        _load_deployment,
        _reconcile_deployment_orders,
    )

    if settings.trading_mode != "paper":
        raise ValueError("emergency flatten requires paper trading mode")
    if confirmation != "FLATTEN":
        raise ValueError("confirmation must be FLATTEN")

    deployment = await _load_deployment(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    preview = await session.scalar(
        select(EmergencyFlattenPreview)
        .where(
            EmergencyFlattenPreview.id == preview_id,
            EmergencyFlattenPreview.deployment_id == deployment.id,
        )
        .with_for_update()
    )
    if preview is None:
        raise LookupError("flatten preview not found")
    if preview.state != "previewed":
        raise ValueError(f"flatten preview is {preview.state}")
    if preview.expires_at < datetime.now(UTC):
        preview.state = "expired"
        await session.flush()
        raise ValueError("flatten preview expired")

    kill_switch = await lock_kill_switch(session)
    policy = await load_deployment_policy(session, deployment)

    try:
        clock = await asyncio.to_thread(gateway.get_clock)
        asset = await asyncio.to_thread(gateway.get_asset, "SPY")
        account = await asyncio.to_thread(gateway.get_account)
        positions = await asyncio.to_thread(gateway.list_positions)
    except (BrokerDisabled, BrokerUnavailable) as exc:
        preview.state = "failed"
        await _append_risk_audit(
            session,
            actor_id=owner_id,
            action="flatten_failed",
            deployment_id=deployment.id,
            flatten_preview_id=preview.id,
            detail={"error": str(exc)},
        )
        await session.flush()
        raise ValueError("broker is unavailable") from exc

    observed_qty = spy_position_qty(positions)
    current_hash = position_hash(
        symbol="SPY",
        qty=observed_qty,
        price=_decimal(preview.sizing_price),
    )
    if current_hash != preview.position_hash or observed_qty != _decimal(
        preview.order_qty
    ):
        preview.state = "failed"
        await _append_risk_audit(
            session,
            actor_id=owner_id,
            action="flatten_failed",
            deployment_id=deployment.id,
            flatten_preview_id=preview.id,
            detail={"error": "position changed since preview"},
        )
        await session.flush()
        raise ValueError("broker position changed since preview")

    context = RiskEvaluationContext(
        symbol="SPY",
        order_side="sell",
        order_qty=_decimal(preview.order_qty),
        sizing_price=_decimal(preview.sizing_price),
        observed_qty=observed_qty,
        target_qty=Decimal("0"),
        account_equity=account.equity,
        buying_power=account.buying_power,
        reconciliation_status=cast(Any, deployment.reconciliation_status),
        market_open=clock.is_open,
        asset_tradable=asset.tradable,
        as_of_session=clock.timestamp.date(),
        last_bar_session=clock.timestamp.date(),
        positions=positions,
        broker_available=True,
    )
    evaluation = await evaluate_and_persist(
        session,
        deployment=deployment,
        policy=policy,
        purpose="emergency_flatten",
        context=context,
        kill_switch_engaged=kill_switch.engaged,
        flatten_preview_id=preview.id,
    )
    if not evaluation.authorized:
        preview.state = "failed"
        await _append_risk_audit(
            session,
            actor_id=owner_id,
            action="flatten_failed",
            deployment_id=deployment.id,
            evaluation_id=evaluation.id,
            flatten_preview_id=preview.id,
            detail={"error": "risk evaluation denied"},
        )
        await session.flush()
        raise ValueError("risk evaluation denied flatten")

    await _cancel_open_system_orders(
        session, gateway, deployment_id=deployment.id, actor_id=owner_id
    )

    client_order_id = build_flatten_client_order_id(
        deployment_id=deployment.id,
        preview_id=preview.id,
    )
    existing = await session.scalar(
        select(BrokerOrderRecord).where(
            BrokerOrderRecord.client_order_id == client_order_id
        )
    )
    if existing is not None:
        preview.state = "confirmed"
        await session.flush()
        return existing

    request = PaperMarketOrderRequest(
        symbol="SPY",
        qty=_decimal(preview.order_qty),
        side="sell",
        client_order_id=client_order_id,
    )
    try:
        provider_order = await asyncio.to_thread(
            gateway.submit_paper_market_order, request
        )
    except BrokerUnavailable as exc:
        preview.state = "failed"
        await _append_risk_audit(
            session,
            actor_id=owner_id,
            action="flatten_failed",
            deployment_id=deployment.id,
            evaluation_id=evaluation.id,
            flatten_preview_id=preview.id,
            detail={"error": str(exc)},
        )
        await session.flush()
        raise ValueError("broker unavailable during flatten") from exc

    record = BrokerOrderRecord(
        id=uuid.uuid4(),
        intent_id=None,
        client_order_id=client_order_id,
        broker_order_id=provider_order.id,
        status=map_provider_order_status(provider_order.status),
        filled_qty=provider_order.filled_qty,
        filled_avg_price=provider_order.filled_avg_price,
    )
    session.add(record)
    _append_order_event(
        session,
        record=record,
        from_status=None,
        to_status=cast(BrokerOrderStatus, record.status),
        filled_qty=_decimal(record.filled_qty),
        filled_avg_price=record.filled_avg_price,
        provider_status=provider_order.status,
    )
    if is_terminal_order_status(cast(BrokerOrderStatus, record.status)):
        deployment.expected_qty = apply_fill_to_expected_qty(
            expected_qty=_decimal(deployment.expected_qty),
            side="sell",
            filled_qty=_decimal(record.filled_qty),
        )
    preview.state = "confirmed"
    await _append_risk_audit(
        session,
        actor_id=owner_id,
        action="flatten_confirmed",
        deployment_id=deployment.id,
        evaluation_id=evaluation.id,
        flatten_preview_id=preview.id,
        detail={
            "client_order_id": client_order_id,
            "broker_order_id": provider_order.id,
        },
        idempotency_key=idempotency_key,
    )
    await _reconcile_deployment_orders(session, gateway, deployment)
    await session.flush()
    return record
