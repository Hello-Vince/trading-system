from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal, cast

import polars as pl
import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from trading_system import __version__
from trading_system.application.artifacts import json_bytes
from trading_system.application.observability import (
    bind_alert_sinks,
    build_alert_sinks,
    emit_operational_alert,
)
from trading_system.application.paper_trading import (
    _load_bars_for_release,
    _load_release,
    _reconcile_deployment_orders,
    _signal_from_bars,
    submit_trading_decision,
)
from trading_system.application.repositories import request_digest
from trading_system.application.risk import (
    evaluate_and_persist,
    get_kill_switch_state,
    load_deployment_policy,
    lock_kill_switch,
)
from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerDisabled,
    BrokerGateway,
    BrokerUnavailable,
    MarketClock,
    MarketSession,
)
from trading_system.domain.data import bars_to_parquet
from trading_system.domain.interfaces import MarketDataProvider
from trading_system.domain.observability import NO_TRADE_ALERT_KINDS, AlertSink
from trading_system.domain.paper_session import (
    MAX_OPEN_WAIT,
    NEW_YORK,
    DecisionTrigger,
    SessionResolution,
    append_daily_bars,
    resolve_trading_session,
    transition_deployment_state,
)
from trading_system.domain.paper_trading import (
    DecisionInputs,
    NoTradeReason,
    ReconciliationStatus,
    compute_decision_sizing,
    evaluate_pre_trade_gates,
    spy_position_qty,
)
from trading_system.domain.releases import assert_paper_deployable
from trading_system.domain.risk import RiskEvaluationContext
from trading_system.infrastructure.broker import calendar_window
from trading_system.infrastructure.models import (
    Dataset,
    OrderIntent,
    PaperDeployment,
    PaperDeploymentEvent,
    StrategyRelease,
    TradingDecision,
)
from trading_system.infrastructure.storage import S3ArtifactStore
from trading_system.logging import bind_trading_context

DeploymentAction = Literal["activate", "pause"]
logger = structlog.get_logger(__name__)


def decision_object_prefix(
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    execution_session: date,
) -> str:
    return (
        f"owners/{owner_id}/paper-deployments/{deployment_id}"
        f"/sessions/{execution_session.isoformat()}"
    )


async def _load_deployment_for_update(
    session: AsyncSession, deployment_id: uuid.UUID
) -> PaperDeployment | None:
    return cast(
        PaperDeployment | None,
        await session.scalar(
            select(PaperDeployment)
            .where(PaperDeployment.id == deployment_id)
            .with_for_update()
        ),
    )


async def _load_deployment_owned(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
) -> PaperDeployment:
    deployment = await _load_deployment_for_update(session, deployment_id)
    if deployment is None or deployment.owner_id != owner_id:
        raise LookupError("paper deployment not found")
    return deployment


async def _transition_deployment(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    action: DeploymentAction,
    idempotency_key: str | None,
    require_clean: bool = False,
) -> PaperDeployment:
    if idempotency_key is not None:
        existing = await session.scalar(
            select(PaperDeploymentEvent).where(
                PaperDeploymentEvent.deployment_id == deployment_id,
                PaperDeploymentEvent.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            deployment = await _load_deployment_owned(
                session, owner_id=owner_id, deployment_id=deployment_id
            )
            return deployment

    deployment = await _load_deployment_owned(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    release = await _load_release(session, deployment.release_id)
    if action == "activate":
        assert_paper_deployable(cast(Any, release.state))
        if require_clean and deployment.reconciliation_status != "clean":
            raise ValueError(
                f"deployment reconciliation is {deployment.reconciliation_status}"
            )

    current = deployment.state
    next_state = transition_deployment_state(current, action)
    if next_state is None:
        return deployment

    payload = {"deployment_id": str(deployment_id), "action": action}
    digest = request_digest(payload)
    deployment.state = next_state
    event = PaperDeploymentEvent(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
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
        await session.refresh(deployment)
        if deployment.state != next_state:
            raise ValueError(
                f"invalid transition from {deployment.state} via {action}"
            ) from exc
    return deployment


async def activate_paper_deployment(
    session: AsyncSession,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    idempotency_key: str | None,
) -> PaperDeployment:
    if settings.trading_mode == "disabled":
        raise ValueError("trading is disabled")
    if await get_kill_switch_state(session):
        raise ValueError("kill switch is engaged")
    return await _transition_deployment(
        session,
        owner_id=owner_id,
        deployment_id=deployment_id,
        action="activate",
        idempotency_key=idempotency_key,
        require_clean=True,
    )


async def pause_paper_deployment(
    session: AsyncSession,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    idempotency_key: str | None,
) -> PaperDeployment:
    if settings.trading_mode == "disabled":
        raise ValueError("trading is disabled")
    return await _transition_deployment(
        session,
        owner_id=owner_id,
        deployment_id=deployment_id,
        action="pause",
        idempotency_key=idempotency_key,
    )


async def list_trading_decisions(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    outcome: str | None = None,
    no_trade_reason: str | None = None,
    limit: int = 100,
) -> list[TradingDecision]:
    deployment = await session.scalar(
        select(PaperDeployment).where(
            PaperDeployment.id == deployment_id,
            PaperDeployment.owner_id == owner_id,
        )
    )
    if deployment is None:
        raise LookupError("paper deployment not found")
    query = select(TradingDecision).where(
        TradingDecision.deployment_id == deployment_id
    )
    if outcome is not None:
        query = query.where(TradingDecision.outcome == outcome)
    if no_trade_reason is not None:
        query = query.where(TradingDecision.no_trade_reason == no_trade_reason)
    query = query.order_by(TradingDecision.created_at.desc()).limit(limit)
    return list((await session.scalars(query)).all())


async def list_active_deployment_ids(session: AsyncSession) -> list[str]:
    values = (
        await session.scalars(
            select(PaperDeployment.id).where(PaperDeployment.state == "active")
        )
    ).all()
    return [str(value) for value in values]


async def resolve_paper_session_wait(
    gateway: BrokerGateway,
) -> dict[str, Any]:
    clock = await asyncio.to_thread(gateway.get_clock)
    start, end = calendar_window(clock)
    calendar = await asyncio.to_thread(gateway.get_calendar, start, end)
    resolution = resolve_trading_session(clock=clock, calendar=calendar)
    wait_seconds = 0
    if resolution.wait_until is not None:
        delta = resolution.wait_until - clock.timestamp.astimezone(NEW_YORK)
        wait_seconds = max(0, int(delta.total_seconds()))
    return {
        "wait_seconds": min(wait_seconds, int(MAX_OPEN_WAIT.total_seconds())),
        "execution_session": (
            resolution.execution_session.isoformat()
            if resolution.execution_session is not None
            else clock.timestamp.astimezone(NEW_YORK).date().isoformat()
        ),
        "no_trade_reason": resolution.no_trade_reason,
    }


def _serialize_clock(clock: MarketClock) -> dict[str, Any]:
    return {
        "timestamp": clock.timestamp.isoformat(),
        "is_open": clock.is_open,
        "next_open": clock.next_open.isoformat(),
        "next_close": clock.next_close.isoformat(),
    }


def _serialize_sessions(sessions: tuple[MarketSession, ...]) -> list[dict[str, Any]]:
    return [
        {
            "session_date": session.session_date.isoformat(),
            "open": session.open.isoformat(),
            "close": session.close.isoformat(),
        }
        for session in sessions
    ]


async def _write_decision_artifacts(
    store: S3ArtifactStore,
    *,
    prefix: str,
    manifest: dict[str, Any],
    bars: pl.DataFrame | None,
) -> None:
    await asyncio.to_thread(
        store.put_bytes,
        f"{prefix}/manifest.json",
        json_bytes(manifest),
        "application/json",
    )
    if bars is not None:
        await asyncio.to_thread(
            store.put_bytes,
            f"{prefix}/bars.parquet",
            bars_to_parquet(bars),
            "application/parquet",
        )


async def _persist_no_trade_decision(
    session: AsyncSession,
    store: S3ArtifactStore,
    *,
    deployment: PaperDeployment,
    release: StrategyRelease,
    execution_session: date,
    as_of_session: date,
    trigger: DecisionTrigger,
    reason: NoTradeReason,
    workflow_id: str,
    resolution: SessionResolution | None = None,
    clock: MarketClock | None = None,
    calendar: tuple[MarketSession, ...] | None = None,
    signal_long: bool = False,
    observed_qty: Decimal = Decimal("0"),
    target_qty: Decimal = Decimal("0"),
    delta_qty: Decimal = Decimal("0"),
    sizing_price: Decimal = Decimal("0"),
    combined_content_sha256: str | None = None,
    sinks: tuple[AlertSink, ...] | None = None,
) -> TradingDecision:
    existing = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.deployment_id == deployment.id,
            TradingDecision.as_of_session == as_of_session,
        )
    )
    if existing is not None:
        kind = NO_TRADE_ALERT_KINDS.get(reason)
        if kind is not None:
            await emit_operational_alert(
                session,
                kind=kind,
                deployment_id=deployment.id,
                as_of_session=as_of_session,
                detail={"no_trade_reason": reason},
                sinks=sinks,
            )
        return existing

    prefix = decision_object_prefix(
        owner_id=deployment.owner_id,
        deployment_id=deployment.id,
        execution_session=execution_session,
    )
    decision = TradingDecision(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        as_of_session=as_of_session,
        dataset_content_sha256=combined_content_sha256
        or release.dataset_content_sha256,
        signal_long=signal_long,
        observed_qty=observed_qty,
        target_qty=target_qty,
        delta_qty=delta_qty,
        sizing_price=sizing_price,
        order_side=None,
        order_qty=None,
        outcome="no_trade",
        block_reason=reason,
        trigger=trigger,
        no_trade_reason=reason,
        object_prefix=prefix,
        software_version=__version__,
    )
    session.add(decision)
    await session.flush()
    manifest = {
        "schema_version": 1,
        "deployment_id": str(deployment.id),
        "release_id": str(release.id),
        "execution_session": execution_session.isoformat(),
        "as_of_session": as_of_session.isoformat(),
        "trigger": trigger,
        "workflow_id": workflow_id,
        "outcome": "no_trade",
        "no_trade_reason": reason,
        "software_version": __version__,
        "clock": _serialize_clock(clock) if clock is not None else None,
        "calendar": _serialize_sessions(calendar) if calendar is not None else None,
        "resolution": (
            {
                "execution_session": (
                    resolution.execution_session.isoformat()
                    if resolution.execution_session is not None
                    else None
                ),
                "last_completed_session": (
                    resolution.last_completed_session.isoformat()
                    if resolution.last_completed_session is not None
                    else None
                ),
                "no_trade_reason": resolution.no_trade_reason,
            }
            if resolution is not None
            else None
        ),
        "combined_content_sha256": combined_content_sha256,
    }
    await _write_decision_artifacts(store, prefix=prefix, manifest=manifest, bars=None)
    kind = NO_TRADE_ALERT_KINDS.get(reason)
    if kind is not None:
        await emit_operational_alert(
            session,
            kind=kind,
            deployment_id=deployment.id,
            as_of_session=as_of_session,
            detail={"no_trade_reason": reason},
            sinks=sinks,
        )
    return decision


async def run_daily_paper_session(
    session: AsyncSession,
    store: S3ArtifactStore,
    gateway: BrokerGateway,
    market_data: MarketDataProvider | None,
    settings: Settings,
    *,
    deployment_id: uuid.UUID,
    trigger: DecisionTrigger,
    workflow_id: str,
    cancelled: bool = False,
    alert_sinks: tuple[AlertSink, ...] | None = None,
) -> dict[str, Any]:
    sinks = alert_sinks if alert_sinks is not None else build_alert_sinks(settings)
    bind_alert_sinks(sinks)
    bind_trading_context(deployment_id=deployment_id, workflow_id=workflow_id)
    logger.info("paper.session.stage", stage="started")
    deployment = await _load_deployment_for_update(session, deployment_id)
    if deployment is None:
        raise LookupError("paper deployment not found")
    bind_trading_context(
        owner_id=deployment.owner_id,
        deployment_id=deployment.id,
        workflow_id=workflow_id,
        trigger=trigger,
    )
    release = await _load_release(session, deployment.release_id)

    if settings.trading_mode == "disabled":
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=datetime.now(UTC).date(),
            as_of_session=datetime.now(UTC).date(),
            trigger=trigger,
            reason="trading_disabled",
            workflow_id=workflow_id,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    if cancelled:
        try:
            clock = await asyncio.to_thread(gateway.get_clock)
            execution_session = clock.timestamp.astimezone(NEW_YORK).date()
        except BrokerDisabled, BrokerUnavailable:
            execution_session = datetime.now(UTC).date()
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=execution_session,
            trigger=trigger,
            reason="cancelled",
            workflow_id=workflow_id,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    logger.info("paper.session.stage", stage="reconcile")
    try:
        await _reconcile_deployment_orders(session, gateway, deployment)
    except ValueError:
        clock = await asyncio.to_thread(gateway.get_clock)
        execution_session = clock.timestamp.astimezone(NEW_YORK).date()
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=execution_session,
            trigger=trigger,
            reason="broker_unavailable",
            workflow_id=workflow_id,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    try:
        clock = await asyncio.to_thread(gateway.get_clock)
        start, end = calendar_window(clock)
        calendar = await asyncio.to_thread(gateway.get_calendar, start, end)
    except BrokerDisabled, BrokerUnavailable:
        execution_session = datetime.now(UTC).date()
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=execution_session,
            trigger=trigger,
            reason="broker_unavailable",
            workflow_id=workflow_id,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    resolution = resolve_trading_session(clock=clock, calendar=calendar)
    execution_session = (
        resolution.execution_session or clock.timestamp.astimezone(NEW_YORK).date()
    )
    bind_trading_context(
        as_of_session=(
            resolution.last_completed_session.isoformat()
            if resolution.last_completed_session is not None
            else execution_session.isoformat()
        )
    )

    if resolution.no_trade_reason is not None:
        as_of = resolution.last_completed_session or execution_session
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=as_of,
            trigger=trigger,
            reason=resolution.no_trade_reason,
            workflow_id=workflow_id,
            resolution=resolution,
            clock=clock,
            calendar=calendar,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    assert resolution.last_completed_session is not None
    as_of_session = resolution.last_completed_session

    existing = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.deployment_id == deployment.id,
            TradingDecision.as_of_session == as_of_session,
        )
    )
    if existing is not None and existing.outcome == "submitted":
        await session.flush()
        return {"decision_id": str(existing.id), "outcome": existing.outcome}
    if existing is not None:
        existing_intent = await session.scalar(
            select(OrderIntent).where(OrderIntent.decision_id == existing.id)
        )
        if existing_intent is not None:
            bind_trading_context(decision_id=existing.id, intent_id=existing_intent.id)
            decision, _, _ = await submit_trading_decision(
                session,
                gateway,
                settings,
                owner_id=deployment.owner_id,
                deployment_id=deployment.id,
                decision_id=existing.id,
                payload={},
                idempotency_key=workflow_id,
            )
            await session.flush()
            return {"decision_id": str(decision.id), "outcome": decision.outcome}

    release_bars = await _load_bars_for_release(session, store, release)
    dataset = await session.get(Dataset, release.dataset_id)
    if dataset is None or dataset.end_date is None:
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=as_of_session,
            trigger=trigger,
            reason="missing_bars",
            workflow_id=workflow_id,
            resolution=resolution,
            clock=clock,
            calendar=calendar,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    combined_bars = release_bars
    combined_hash = release.dataset_content_sha256
    appended_sessions: tuple[date, ...] = ()
    if market_data is None:
        last_bar = normalize_last_bar(release_bars, as_of_session)
        if last_bar is None:
            decision = await _persist_no_trade_decision(
                session,
                store,
                deployment=deployment,
                release=release,
                execution_session=execution_session,
                as_of_session=as_of_session,
                trigger=trigger,
                reason="stale_data",
                workflow_id=workflow_id,
                resolution=resolution,
                clock=clock,
                calendar=calendar,
            )
            await session.flush()
            return {"decision_id": str(decision.id), "outcome": decision.outcome}
    else:
        try:
            refresh = append_daily_bars(
                release_bars,
                provider=market_data,
                symbol=deployment.symbol,
                release_end_date=dataset.end_date,
                last_completed_session=as_of_session,
            )
            combined_bars = refresh.bars
            combined_hash = refresh.combined_content_sha256
            appended_sessions = refresh.appended_sessions
        except ValueError as exc:
            reason: NoTradeReason = (
                "missing_bars" if "missing" in str(exc).lower() else "stale_data"
            )
            decision = await _persist_no_trade_decision(
                session,
                store,
                deployment=deployment,
                release=release,
                execution_session=execution_session,
                as_of_session=as_of_session,
                trigger=trigger,
                reason=reason,
                workflow_id=workflow_id,
                resolution=resolution,
                clock=clock,
                calendar=calendar,
            )
            await session.flush()
            return {"decision_id": str(decision.id), "outcome": decision.outcome}

    signal_long, signal_session, sizing_price = _signal_from_bars(
        combined_bars,
        strategy_name=release.strategy_name,
        parameters=dict(release.parameters),
        symbol=release.symbol,
    )
    if signal_session != as_of_session:
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=as_of_session,
            trigger=trigger,
            reason="stale_data",
            workflow_id=workflow_id,
            resolution=resolution,
            clock=clock,
            calendar=calendar,
            combined_content_sha256=combined_hash,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    try:
        account = await asyncio.to_thread(gateway.get_account)
        positions = await asyncio.to_thread(gateway.list_positions)
        asset = await asyncio.to_thread(gateway.get_asset, "SPY")
    except BrokerDisabled, BrokerUnavailable:
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=as_of_session,
            trigger=trigger,
            reason="broker_unavailable",
            workflow_id=workflow_id,
            resolution=resolution,
            clock=clock,
            calendar=calendar,
            signal_long=signal_long,
            combined_content_sha256=combined_hash,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    observed_qty = spy_position_qty(positions)
    sizing = compute_decision_sizing(
        DecisionInputs(
            signal_long=signal_long,
            observed_qty=observed_qty,
            cash=account.cash,
            sizing_price=sizing_price,
            fractionable=asset.fractionable,
        )
    )

    gate_reason = evaluate_pre_trade_gates(
        trading_mode=settings.trading_mode,
        deployment_state=deployment.state,
        release_state=release.state,
        reconciliation_status=cast(Any, deployment.reconciliation_status),
        market_open=clock.is_open,
        asset_tradable=asset.tradable,
        account_blocked=account.trading_blocked or account.account_blocked,
        order_qty=sizing.order_qty,
    )
    if gate_reason is not None:
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=as_of_session,
            trigger=trigger,
            reason=gate_reason,
            workflow_id=workflow_id,
            resolution=resolution,
            clock=clock,
            calendar=calendar,
            signal_long=signal_long,
            observed_qty=observed_qty,
            target_qty=sizing.target_qty,
            delta_qty=sizing.delta_qty,
            sizing_price=sizing_price,
            combined_content_sha256=combined_hash,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    kill_switch = await lock_kill_switch(session)
    if kill_switch.engaged:
        decision = await _persist_no_trade_decision(
            session,
            store,
            deployment=deployment,
            release=release,
            execution_session=execution_session,
            as_of_session=as_of_session,
            trigger=trigger,
            reason="kill_switch_engaged",
            workflow_id=workflow_id,
            resolution=resolution,
            clock=clock,
            calendar=calendar,
            signal_long=signal_long,
            observed_qty=observed_qty,
            target_qty=sizing.target_qty,
            delta_qty=sizing.delta_qty,
            sizing_price=sizing_price,
            combined_content_sha256=combined_hash,
        )
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    policy = await load_deployment_policy(session, deployment)
    risk_context = RiskEvaluationContext(
        symbol=deployment.symbol,
        order_side=sizing.order_side,
        order_qty=sizing.order_qty,
        sizing_price=sizing_price,
        observed_qty=observed_qty,
        target_qty=sizing.target_qty,
        account_equity=account.equity,
        buying_power=account.buying_power,
        reconciliation_status=cast(
            ReconciliationStatus, deployment.reconciliation_status
        ),
        market_open=clock.is_open,
        asset_tradable=asset.tradable,
        as_of_session=as_of_session,
        last_bar_session=as_of_session,
        positions=positions,
        broker_available=True,
    )

    prefix = decision_object_prefix(
        owner_id=deployment.owner_id,
        deployment_id=deployment.id,
        execution_session=execution_session,
    )

    if existing is not None:
        decision = existing
    else:
        outcome = "previewed" if sizing.order_qty is not None else "no_trade"
        decision = TradingDecision(
            id=uuid.uuid4(),
            deployment_id=deployment.id,
            as_of_session=as_of_session,
            dataset_content_sha256=combined_hash,
            signal_long=signal_long,
            observed_qty=observed_qty,
            target_qty=sizing.target_qty,
            delta_qty=sizing.delta_qty,
            sizing_price=sizing_price,
            order_side=sizing.order_side,
            order_qty=sizing.order_qty,
            outcome=outcome,
            block_reason=None if outcome != "no_trade" else "no_delta",
            trigger=trigger,
            no_trade_reason="no_delta" if outcome == "no_trade" else None,
            object_prefix=prefix,
            software_version=__version__,
        )
        session.add(decision)
        try:
            await session.flush()
        except IntegrityError:
            existing = await session.scalar(
                select(TradingDecision).where(
                    TradingDecision.deployment_id == deployment.id,
                    TradingDecision.as_of_session == as_of_session,
                )
            )
            if existing is None:
                raise
            decision = existing

    manifest = {
        "schema_version": 1,
        "deployment_id": str(deployment.id),
        "release_id": str(release.id),
        "execution_session": execution_session.isoformat(),
        "as_of_session": as_of_session.isoformat(),
        "trigger": trigger,
        "workflow_id": workflow_id,
        "outcome": decision.outcome,
        "no_trade_reason": decision.no_trade_reason,
        "software_version": __version__,
        "clock": _serialize_clock(clock),
        "calendar": _serialize_sessions(calendar),
        "appended_sessions": [value.isoformat() for value in appended_sessions],
        "combined_content_sha256": combined_hash,
        "signal_long": signal_long,
        "observed_qty": str(observed_qty),
        "target_qty": str(sizing.target_qty),
        "delta_qty": str(sizing.delta_qty),
    }

    if decision.outcome != "no_trade" and sizing.order_qty is not None:
        evaluation = await evaluate_and_persist(
            session,
            deployment=deployment,
            policy=policy,
            purpose="paper_submit",
            context=risk_context,
            kill_switch_engaged=False,
            decision_id=decision.id,
        )
        manifest["risk_evaluation_id"] = str(evaluation.id)
        manifest["risk_authorized"] = evaluation.authorized
        if not evaluation.authorized:
            decision.outcome = "no_trade"
            decision.no_trade_reason = "risk_denied"
            decision.block_reason = "risk_denied"
            decision.order_side = None
            decision.order_qty = None
            manifest["outcome"] = decision.outcome
            manifest["no_trade_reason"] = decision.no_trade_reason
            await _write_decision_artifacts(
                store, prefix=prefix, manifest=manifest, bars=combined_bars
            )
            await session.flush()
            return {"decision_id": str(decision.id), "outcome": decision.outcome}

    await _write_decision_artifacts(
        store, prefix=prefix, manifest=manifest, bars=combined_bars
    )

    if decision.outcome == "no_trade":
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    if decision.outcome == "submitted":
        await session.flush()
        return {"decision_id": str(decision.id), "outcome": decision.outcome}

    logger.info("paper.session.stage", stage="submit")
    bind_trading_context(decision_id=decision.id)
    await session.commit()
    # Submit order using existing idempotent path
    decision, _intent, _record = await submit_trading_decision(
        session,
        gateway,
        settings,
        owner_id=deployment.owner_id,
        deployment_id=deployment.id,
        decision_id=decision.id,
        payload={},
        idempotency_key=workflow_id,
    )
    await session.flush()
    return {"decision_id": str(decision.id), "outcome": decision.outcome}


def normalize_last_bar(bars: pl.DataFrame, as_of_session: date) -> date | None:
    filtered = bars.filter(pl.col("session_date") == as_of_session)
    if filtered.is_empty():
        return None
    return as_of_session
