from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

import polars as pl
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from trading_system import __version__
from trading_system.application.observability import emit_operational_alert
from trading_system.application.releases import snapshot_from_release
from trading_system.application.repositories import request_digest
from trading_system.application.risk import (
    create_default_risk_policy,
    load_deployment_policy,
    lock_kill_switch,
    require_risk_authorization_for_submit,
)
from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerDisabled,
    BrokerGateway,
    BrokerOrder,
    BrokerUnavailable,
    PaperMarketOrderRequest,
)
from trading_system.domain.data import bars_from_bytes
from trading_system.domain.observability import AlertSink
from trading_system.domain.paper_trading import (
    BrokerOrderStatus,
    DecisionInputs,
    OrderSide,
    ReconciliationStatus,
    apply_fill_to_expected_qty,
    build_client_order_id,
    compute_decision_sizing,
    derive_reconciliation_status,
    is_terminal_order_status,
    map_provider_order_status,
    spy_position_qty,
    validate_release_snapshot,
)
from trading_system.domain.releases import assert_paper_deployable
from trading_system.domain.risk import RiskEvaluationContext
from trading_system.domain.strategies import BuiltinStrategyRegistry
from trading_system.infrastructure.models import (
    BrokerOrderEvent,
    BrokerOrderRecord,
    Dataset,
    OrderIntent,
    PaperDeployment,
    StrategyRelease,
    TradingDecision,
)
from trading_system.infrastructure.storage import S3ArtifactStore
from trading_system.logging import bind_trading_context

DECIMAL_ZERO = Decimal("0")
logger = structlog.get_logger(__name__)


async def find_idempotent_deployment(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    idempotency_key: str | None,
) -> PaperDeployment | None:
    if idempotency_key is None:
        return None
    return cast(
        PaperDeployment | None,
        await session.scalar(
            select(PaperDeployment).where(
                PaperDeployment.owner_id == owner_id,
                PaperDeployment.idempotency_key == idempotency_key,
            )
        ),
    )


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


async def _load_release(
    session: AsyncSession, release_id: uuid.UUID
) -> StrategyRelease:
    release = await session.get(StrategyRelease, release_id)
    if release is None:
        raise LookupError("strategy release not found")
    return release


async def _load_deployment(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
) -> PaperDeployment:
    deployment = cast(
        PaperDeployment | None,
        await session.scalar(
            select(PaperDeployment)
            .where(
                PaperDeployment.id == deployment_id,
                PaperDeployment.owner_id == owner_id,
            )
            .with_for_update()
        ),
    )
    if deployment is None:
        raise LookupError("paper deployment not found")
    return deployment


async def _load_decision(
    session: AsyncSession,
    *,
    deployment_id: uuid.UUID,
    decision_id: uuid.UUID,
) -> TradingDecision:
    decision = cast(
        TradingDecision | None,
        await session.scalar(
            select(TradingDecision).where(
                TradingDecision.id == decision_id,
                TradingDecision.deployment_id == deployment_id,
            )
        ),
    )
    if decision is None:
        raise LookupError("trading decision not found")
    return decision


async def _load_bars_for_release(
    session: AsyncSession,
    store: S3ArtifactStore,
    release: StrategyRelease,
) -> pl.DataFrame:
    dataset = await session.get(Dataset, release.dataset_id)
    if dataset is None or dataset.state != "ready" or not dataset.object_prefix:
        raise ValueError("release dataset is not ready")
    if dataset.content_hash != release.dataset_content_sha256:
        raise ValueError("dataset content hash changed since release creation")
    data = await asyncio.to_thread(
        store.get_bytes, f"{dataset.object_prefix}/bars.parquet"
    )
    return bars_from_bytes(data, "parquet")


def _signal_from_bars(
    bars: pl.DataFrame,
    *,
    strategy_name: str,
    parameters: dict[str, Any],
    symbol: str,
) -> tuple[bool, date, Decimal]:
    registry = BuiltinStrategyRegistry()
    strategy = registry.build(strategy_name, parameters)
    targets = strategy.targets(bars)
    if targets.is_empty():
        raise ValueError("insufficient bars for strategy signal")
    last = targets.tail(1).to_dicts()[0]
    signal_long = bool(last["target_weight"] > 0)
    as_of_session = last["session_date"]
    sizing_price = Decimal(str(last["close"]))
    return signal_long, as_of_session, sizing_price


async def create_paper_deployment(
    session: AsyncSession,
    gateway: BrokerGateway,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    release_id: uuid.UUID,
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[PaperDeployment, bool]:
    if settings.trading_mode == "disabled":
        raise ValueError("trading is disabled")

    digest = request_digest(payload)
    existing = await find_idempotent_deployment(
        session, owner_id=owner_id, idempotency_key=idempotency_key
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise ValueError("idempotency key already used with a different payload")
        return existing, False

    release = await _load_release(session, release_id)
    if release.owner_id != owner_id:
        raise LookupError("strategy release not found")
    assert_paper_deployable(cast(Any, release.state))
    validate_release_snapshot(snapshot_from_release(release))

    try:
        positions = await asyncio.to_thread(gateway.list_positions)
    except (BrokerDisabled, BrokerUnavailable) as exc:
        raise ValueError("broker is unavailable") from exc

    expected_qty = spy_position_qty(positions)
    deployment = PaperDeployment(
        id=uuid.uuid4(),
        owner_id=owner_id,
        release_id=release.id,
        state="paused",
        symbol="SPY",
        expected_qty=expected_qty,
        reconciliation_status="clean",
        idempotency_key=idempotency_key,
        request_hash=digest,
    )
    session.add(deployment)
    await session.flush()
    policy = await create_default_risk_policy(
        session,
        owner_id=owner_id,
        deployment_id=deployment.id,
    )
    deployment.risk_policy_id = policy.id
    await session.flush()
    return deployment, True


async def preview_trading_decision(
    session: AsyncSession,
    store: S3ArtifactStore,
    gateway: BrokerGateway,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
) -> TradingDecision:
    if settings.trading_mode == "disabled":
        raise ValueError("trading is disabled")

    deployment = await _load_deployment(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    release = await _load_release(session, deployment.release_id)
    if release.owner_id != owner_id:
        raise LookupError("paper deployment not found")

    try:
        assert_paper_deployable(cast(Any, release.state))
    except ValueError as exc:
        raise ValueError("release is not approved for paper deployment") from exc

    bars = await _load_bars_for_release(session, store, release)
    signal_long, as_of_session, sizing_price = _signal_from_bars(
        bars,
        strategy_name=release.strategy_name,
        parameters=dict(release.parameters),
        symbol=release.symbol,
    )

    existing = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.deployment_id == deployment.id,
            TradingDecision.as_of_session == as_of_session,
        )
    )
    if existing is not None:
        return existing

    try:
        account = await asyncio.to_thread(gateway.get_account)
        positions = await asyncio.to_thread(gateway.list_positions)
        asset = await asyncio.to_thread(gateway.get_asset, "SPY")
    except (BrokerDisabled, BrokerUnavailable) as exc:
        raise ValueError("broker is unavailable") from exc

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

    if deployment.reconciliation_status != "clean":
        decision = TradingDecision(
            id=uuid.uuid4(),
            deployment_id=deployment.id,
            as_of_session=as_of_session,
            dataset_content_sha256=release.dataset_content_sha256,
            signal_long=signal_long,
            observed_qty=observed_qty,
            target_qty=sizing.target_qty,
            delta_qty=sizing.delta_qty,
            sizing_price=sizing_price,
            order_side=sizing.order_side,
            order_qty=sizing.order_qty,
            outcome="blocked",
            block_reason=f"deployment reconciliation is {deployment.reconciliation_status}",
            software_version=__version__,
        )
        session.add(decision)
        await session.flush()
        return decision

    outcome = "previewed" if sizing.order_qty is not None else "no_trade"
    decision = TradingDecision(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        as_of_session=as_of_session,
        dataset_content_sha256=release.dataset_content_sha256,
        signal_long=signal_long,
        observed_qty=observed_qty,
        target_qty=sizing.target_qty,
        delta_qty=sizing.delta_qty,
        sizing_price=sizing_price,
        order_side=sizing.order_side,
        order_qty=sizing.order_qty,
        outcome=outcome,
        block_reason=None,
        software_version=__version__,
    )
    session.add(decision)
    await session.flush()
    return decision


def _append_order_event(
    session: AsyncSession,
    *,
    record: BrokerOrderRecord,
    from_status: BrokerOrderStatus | None,
    to_status: BrokerOrderStatus,
    filled_qty: Decimal,
    filled_avg_price: Decimal | None,
    provider_status: str | None,
) -> None:
    if (
        from_status == to_status
        and record.filled_qty == filled_qty
        and record.filled_avg_price == filled_avg_price
    ):
        return
    session.add(
        BrokerOrderEvent(
            id=uuid.uuid4(),
            broker_order_id=record.id,
            from_status=from_status,
            to_status=to_status,
            filled_qty=filled_qty,
            filled_avg_price=filled_avg_price,
            provider_status=provider_status,
        )
    )


def _sync_broker_order_record(
    session: AsyncSession,
    record: BrokerOrderRecord,
    provider_order: BrokerOrder,
) -> BrokerOrderStatus:
    mapped = map_provider_order_status(provider_order.status)
    filled_qty = provider_order.filled_qty
    filled_avg = provider_order.filled_avg_price
    previous = cast(BrokerOrderStatus, record.status)
    if (
        previous != mapped
        or _decimal(record.filled_qty) != filled_qty
        or record.filled_avg_price != filled_avg
    ):
        _append_order_event(
            session,
            record=record,
            from_status=previous,
            to_status=mapped,
            filled_qty=filled_qty,
            filled_avg_price=filled_avg,
            provider_status=provider_order.status,
        )
    record.broker_order_id = provider_order.id
    record.status = mapped
    record.filled_qty = filled_qty
    record.filled_avg_price = filled_avg
    return mapped


async def _reconcile_deployment_orders(
    session: AsyncSession,
    gateway: BrokerGateway,
    deployment: PaperDeployment,
    *,
    as_of_session: date | None = None,
    sinks: tuple[AlertSink, ...] | None = None,
) -> None:
    orders = cast(
        list[BrokerOrderRecord],
        (
            await session.scalars(
                select(BrokerOrderRecord)
                .join(OrderIntent, OrderIntent.id == BrokerOrderRecord.intent_id)
                .join(TradingDecision, TradingDecision.id == OrderIntent.decision_id)
                .where(TradingDecision.deployment_id == deployment.id)
            )
        ).all(),
    )

    has_unresolved = False
    for record in orders:
        provider_order = await asyncio.to_thread(
            gateway.get_order_by_client_id, record.client_order_id
        )
        if provider_order is None:
            if not is_terminal_order_status(cast(BrokerOrderStatus, record.status)):
                has_unresolved = True
            continue
        status = _sync_broker_order_record(session, record, provider_order)
        if not is_terminal_order_status(status):
            has_unresolved = True
        intent = await session.scalar(
            select(OrderIntent).where(OrderIntent.id == record.intent_id)
        )
        if intent is not None and status in {"filled", "rejected", "cancelled"}:
            intent.state = "submitted"

    try:
        broker_qty = spy_position_qty(await asyncio.to_thread(gateway.list_positions))
    except (BrokerDisabled, BrokerUnavailable) as exc:
        raise ValueError("broker is unavailable") from exc

    deployment.reconciliation_status = derive_reconciliation_status(
        expected_qty=_decimal(deployment.expected_qty),
        broker_qty=broker_qty,
        has_unresolved_orders=has_unresolved,
    )
    deployment.last_reconciled_at = datetime.now(UTC)
    bind_trading_context(
        deployment_id=deployment.id,
        reconciliation_status=deployment.reconciliation_status,
    )
    logger.info(
        "paper.reconcile.completed",
        reconciliation_status=deployment.reconciliation_status,
    )
    session_day = as_of_session or datetime.now(UTC).date()
    if deployment.reconciliation_status == "unresolved_order":
        await emit_operational_alert(
            session,
            kind="failed_reconciliation",
            deployment_id=deployment.id,
            as_of_session=session_day,
            detail={"reconciliation_status": deployment.reconciliation_status},
            sinks=sinks,
        )
    elif deployment.reconciliation_status == "position_drift":
        await emit_operational_alert(
            session,
            kind="position_drift",
            deployment_id=deployment.id,
            as_of_session=session_day,
            detail={"reconciliation_status": deployment.reconciliation_status},
            sinks=sinks,
        )


async def reconcile_paper_deployment(
    session: AsyncSession,
    gateway: BrokerGateway,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
) -> PaperDeployment:
    if settings.trading_mode == "disabled":
        raise ValueError("trading is disabled")

    deployment = await _load_deployment(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    await _reconcile_deployment_orders(session, gateway, deployment)
    await session.flush()
    return deployment


async def submit_trading_decision(
    session: AsyncSession,
    gateway: BrokerGateway,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    deployment_id: uuid.UUID,
    decision_id: uuid.UUID,
    payload: dict[str, Any],
    idempotency_key: str | None,
) -> tuple[TradingDecision, OrderIntent | None, BrokerOrderRecord | None]:
    _ = payload
    if settings.trading_mode == "disabled":
        raise ValueError("trading is disabled")

    deployment = await _load_deployment(
        session, owner_id=owner_id, deployment_id=deployment_id
    )
    decision = await _load_decision(
        session, deployment_id=deployment.id, decision_id=decision_id
    )
    release = await _load_release(session, deployment.release_id)
    if release.owner_id != owner_id:
        raise LookupError("paper deployment not found")

    if idempotency_key is not None:
        existing_intent = await session.scalar(
            select(OrderIntent)
            .join(TradingDecision, TradingDecision.id == OrderIntent.decision_id)
            .where(
                TradingDecision.deployment_id == deployment.id,
                OrderIntent.client_order_id
                == build_client_order_id(
                    deployment_id=deployment.id,
                    as_of_session=decision.as_of_session,
                    symbol=deployment.symbol,
                    decision_id=decision.id,
                ),
            )
        )
        if existing_intent is not None:
            record = await session.scalar(
                select(BrokerOrderRecord).where(
                    BrokerOrderRecord.intent_id == existing_intent.id
                )
            )
            await _reconcile_deployment_orders(session, gateway, deployment)
            if decision.outcome != "submitted":
                decision.outcome = "submitted"
            return decision, existing_intent, record

    try:
        assert_paper_deployable(cast(Any, release.state))
    except ValueError as exc:
        raise ValueError("release is not approved for paper deployment") from exc

    if decision.outcome == "no_trade":
        raise ValueError("decision requires no order")
    if decision.outcome == "blocked":
        raise ValueError(decision.block_reason or "decision is blocked")
    if decision.order_side is None or decision.order_qty is None:
        raise ValueError("decision has no order quantity")

    if deployment.reconciliation_status != "clean":
        raise ValueError(
            f"deployment reconciliation is {deployment.reconciliation_status}"
        )

    try:
        clock = await asyncio.to_thread(gateway.get_clock)
        asset = await asyncio.to_thread(gateway.get_asset, "SPY")
        account = await asyncio.to_thread(gateway.get_account)
        positions = await asyncio.to_thread(gateway.list_positions)
    except (BrokerDisabled, BrokerUnavailable) as exc:
        raise ValueError("broker is unavailable") from exc

    if not clock.is_open:
        raise ValueError("market is closed")
    if not asset.tradable:
        raise ValueError("SPY is not tradable")
    if account.trading_blocked or account.account_blocked:
        raise ValueError("account trading is blocked")

    observed_qty = spy_position_qty(positions)
    if observed_qty != _decimal(decision.observed_qty):
        raise ValueError("broker position changed since decision preview")

    kill_switch = await lock_kill_switch(session)
    policy = await load_deployment_policy(session, deployment)
    risk_context = RiskEvaluationContext(
        symbol=deployment.symbol,
        order_side=cast(OrderSide, decision.order_side),
        order_qty=_decimal(decision.order_qty),
        sizing_price=_decimal(decision.sizing_price),
        observed_qty=observed_qty,
        target_qty=_decimal(decision.target_qty),
        account_equity=account.equity,
        buying_power=account.buying_power,
        reconciliation_status=cast(
            ReconciliationStatus, deployment.reconciliation_status
        ),
        market_open=clock.is_open,
        asset_tradable=asset.tradable,
        as_of_session=decision.as_of_session,
        last_bar_session=decision.as_of_session,
        positions=positions,
        broker_available=True,
    )
    await require_risk_authorization_for_submit(
        session,
        deployment=deployment,
        decision=decision,
        policy=policy,
        kill_switch=kill_switch,
        context=risk_context,
    )

    client_order_id = build_client_order_id(
        deployment_id=deployment.id,
        as_of_session=decision.as_of_session,
        symbol=deployment.symbol,
        decision_id=decision.id,
    )

    intent = await session.scalar(
        select(OrderIntent).where(OrderIntent.decision_id == decision.id)
    )
    if intent is None:
        intent = OrderIntent(
            id=uuid.uuid4(),
            decision_id=decision.id,
            client_order_id=client_order_id,
            state="pending",
            side=decision.order_side,
            qty=decision.order_qty,
        )
        session.add(intent)
        await session.flush()

    await session.commit()
    bind_trading_context(
        decision_id=decision.id,
        intent_id=intent.id,
        client_order_id=client_order_id,
    )
    logger.info("paper.session.stage", stage="intent_persisted")

    record = await session.scalar(
        select(BrokerOrderRecord).where(BrokerOrderRecord.intent_id == intent.id)
    )

    if intent.state in {"submitted", "unknown"} or record is not None:
        provider_order = await asyncio.to_thread(
            gateway.get_order_by_client_id, client_order_id
        )
        if provider_order is None:
            intent.state = "unknown"
            logger.info("paper.order.unknown", client_order_id=client_order_id)
            await _reconcile_deployment_orders(session, gateway, deployment)
            decision.outcome = "submitted"
            await session.flush()
            return decision, intent, record

        if record is None:
            record = BrokerOrderRecord(
                id=uuid.uuid4(),
                intent_id=intent.id,
                client_order_id=client_order_id,
                broker_order_id=provider_order.id,
                status=map_provider_order_status(provider_order.status),
                filled_qty=provider_order.filled_qty,
                filled_avg_price=provider_order.filled_avg_price,
            )
            session.add(record)
        else:
            _sync_broker_order_record(session, record, provider_order)
        intent.state = "submitted"
        decision.outcome = "submitted"
        await _reconcile_deployment_orders(session, gateway, deployment)
        await session.flush()
        return decision, intent, record

    request = PaperMarketOrderRequest(
        symbol=deployment.symbol,
        qty=_decimal(decision.order_qty),
        side=cast(OrderSide, decision.order_side),
        client_order_id=client_order_id,
    )

    try:
        provider_order = await asyncio.to_thread(
            gateway.submit_paper_market_order, request
        )
        intent.state = "submitted"
        logger.info("paper.order.submit", client_order_id=client_order_id)
    except BrokerUnavailable:
        intent.state = "unknown"
        logger.info("paper.order.unknown", client_order_id=client_order_id)
        provider_order = await asyncio.to_thread(
            gateway.get_order_by_client_id, client_order_id
        )
        if provider_order is None:
            await _reconcile_deployment_orders(session, gateway, deployment)
            decision.outcome = "submitted"
            await session.flush()
            return decision, intent, None

    if provider_order is not None:
        record = BrokerOrderRecord(
            id=uuid.uuid4(),
            intent_id=intent.id,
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
                side=cast(OrderSide, intent.side),
                filled_qty=_decimal(record.filled_qty),
            )

    decision.outcome = "submitted"
    await _reconcile_deployment_orders(session, gateway, deployment)
    await session.flush()
    return decision, intent, record
