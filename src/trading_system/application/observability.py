from __future__ import annotations

import uuid
from contextvars import ContextVar
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from trading_system.config import Settings
from trading_system.domain.observability import (
    AlertKind,
    AlertSink,
    DecisionMetricRow,
    DeploymentMetricRow,
    OperationalAlert,
    OrderMetricRow,
    aggregate_operational_metrics,
    alert_fingerprint,
    alert_severity,
    snapshot_as_json,
)
from trading_system.infrastructure.alerts import LogAlertSink, WebhookAlertSink
from trading_system.infrastructure.metrics import process_broker_metrics
from trading_system.infrastructure.models import (
    BrokerOrderRecord,
    OperationalAlertRecord,
    OrderIntent,
    PaperDeployment,
    TradingDecision,
)

logger = structlog.get_logger(__name__)
_alert_sinks_var: ContextVar[tuple[AlertSink, ...] | None] = ContextVar(
    "trading_alert_sinks", default=None
)


def bind_alert_sinks(sinks: tuple[AlertSink, ...]) -> None:
    _alert_sinks_var.set(sinks)


def reset_alert_sinks(token: object | None = None) -> None:
    _alert_sinks_var.set(None)


def resolved_alert_sinks(
    sinks: tuple[AlertSink, ...] | None,
) -> tuple[AlertSink, ...]:
    if sinks is not None:
        return sinks
    bound = _alert_sinks_var.get()
    if bound is not None:
        return bound
    return (LogAlertSink(),)


def build_alert_sinks(settings: Settings) -> tuple[AlertSink, ...]:
    sinks: list[AlertSink] = [LogAlertSink()]
    webhook = (
        settings.alert_webhook_url.get_secret_value()
        if settings.alert_webhook_url
        else None
    )
    if webhook:
        sinks.append(WebhookAlertSink(webhook))
    return tuple(sinks)


async def emit_operational_alert(
    session: AsyncSession,
    *,
    kind: AlertKind,
    deployment_id: uuid.UUID | None,
    as_of_session: date | None,
    detail: dict[str, Any],
    extra: str = "",
    sinks: tuple[AlertSink, ...] | None = None,
) -> OperationalAlertRecord | None:
    fingerprint = alert_fingerprint(
        kind=kind,
        deployment_id=str(deployment_id) if deployment_id is not None else None,
        as_of_session=as_of_session,
        extra=extra,
    )
    try:
        existing = await session.scalar(
            select(OperationalAlertRecord).where(
                OperationalAlertRecord.fingerprint == fingerprint
            )
        )
        if existing is not None:
            return existing
        record = OperationalAlertRecord(
            id=uuid.uuid4(),
            kind=kind,
            severity=alert_severity(kind),
            deployment_id=deployment_id,
            as_of_session=as_of_session,
            fingerprint=fingerprint,
            detail=detail,
        )
        try:
            async with session.begin_nested():
                session.add(record)
                await session.flush()
        except IntegrityError:
            duplicate = await session.scalar(
                select(OperationalAlertRecord).where(
                    OperationalAlertRecord.fingerprint == fingerprint
                )
            )
            return duplicate
        alert = OperationalAlert(
            kind=kind,
            severity=alert_severity(kind),
            fingerprint=fingerprint,
            detail=detail,
            deployment_id=str(deployment_id) if deployment_id is not None else None,
            as_of_session=as_of_session,
        )
        for sink in resolved_alert_sinks(sinks):
            try:
                sink.emit(alert)
            except Exception:
                logger.warning(
                    "operational.alert_delivery_failed",
                    kind=kind,
                    fingerprint=fingerprint,
                )
        return record
    except Exception:
        logger.warning("operational.alert_persist_failed", kind=kind)
        return None


async def list_operational_alerts(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    kind: str | None = None,
    limit: int = 100,
) -> list[OperationalAlertRecord]:
    query = (
        select(OperationalAlertRecord)
        .outerjoin(
            PaperDeployment,
            PaperDeployment.id == OperationalAlertRecord.deployment_id,
        )
        .where(
            (OperationalAlertRecord.deployment_id.is_(None))
            | (PaperDeployment.owner_id == owner_id)
        )
        .order_by(OperationalAlertRecord.created_at.desc())
        .limit(limit)
    )
    if kind is not None:
        query = query.where(OperationalAlertRecord.kind == kind)
    return list((await session.scalars(query)).all())


def _decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


async def collect_operational_metrics(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    now: datetime | None = None,
) -> dict[str, Any]:
    deployments = list(
        (
            await session.scalars(
                select(PaperDeployment).where(PaperDeployment.owner_id == owner_id)
            )
        ).all()
    )
    deployment_ids = [row.id for row in deployments]
    decisions: list[TradingDecision] = []
    orders: list[tuple[BrokerOrderRecord, OrderIntent, TradingDecision]] = []
    if deployment_ids:
        decisions = list(
            (
                await session.scalars(
                    select(TradingDecision).where(
                        TradingDecision.deployment_id.in_(deployment_ids)
                    )
                )
            ).all()
        )
        order_rows = (
            await session.execute(
                select(BrokerOrderRecord, OrderIntent, TradingDecision)
                .join(OrderIntent, OrderIntent.id == BrokerOrderRecord.intent_id)
                .join(TradingDecision, TradingDecision.id == OrderIntent.decision_id)
                .where(TradingDecision.deployment_id.in_(deployment_ids))
            )
        ).all()
        orders = [
            (
                cast(BrokerOrderRecord, record),
                cast(OrderIntent, intent),
                cast(TradingDecision, decision),
            )
            for record, intent, decision in order_rows
        ]
    snapshot = aggregate_operational_metrics(
        decisions=[
            DecisionMetricRow(outcome=row.outcome, no_trade_reason=row.no_trade_reason)
            for row in decisions
        ],
        orders=[
            OrderMetricRow(
                status=record.status,
                side=intent.side,
                sizing_price=_decimal(decision.sizing_price),
                filled_avg_price=(
                    _decimal(record.filled_avg_price)
                    if record.filled_avg_price is not None
                    else None
                ),
            )
            for record, intent, decision in orders
        ],
        deployments=[
            DeploymentMetricRow(
                reconciliation_status=row.reconciliation_status,
                last_reconciled_at=row.last_reconciled_at,
            )
            for row in deployments
        ],
        broker_calls=process_broker_metrics().calls(),
        now=now or datetime.now(UTC),
    )
    return snapshot_as_json(snapshot)
