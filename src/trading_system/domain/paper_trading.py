from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from typing import Literal

from trading_system.domain.broker import BrokerPosition
from trading_system.domain.releases import ReleaseSnapshot
from trading_system.domain.strategies import (
    SUPPORTED_STRATEGIES,
    BuiltinStrategyRegistry,
)

NoTradeReason = Literal[
    "paused",
    "holiday",
    "market_closed",
    "stale_data",
    "missing_bars",
    "unresolved_order",
    "position_drift",
    "broker_unavailable",
    "release_not_approved",
    "trading_disabled",
    "spy_not_tradable",
    "account_blocked",
    "no_delta",
    "cancelled",
    "kill_switch_engaged",
    "risk_denied",
]

DeploymentState = Literal["paused", "active"]
ReconciliationStatus = Literal["clean", "unresolved_order", "position_drift"]
DecisionOutcome = Literal["previewed", "no_trade", "submitted", "blocked"]
IntentState = Literal["pending", "submitted", "unknown"]
BrokerOrderStatus = Literal[
    "submitted",
    "partially_filled",
    "filled",
    "rejected",
    "cancelled",
    "unknown",
]
OrderSide = Literal["buy", "sell"]

TERMINAL_ORDER_STATUSES: frozenset[BrokerOrderStatus] = frozenset(
    {"filled", "rejected", "cancelled"}
)

NON_TERMINAL_PROVIDER_STATUSES: frozenset[str] = frozenset(
    {
        "new",
        "accepted",
        "pending_new",
        "partially_filled",
        "pending_cancel",
        "pending_replace",
        "done_for_day",
        "stopped",
        "suspended",
        "calculated",
        "accepted_for_bidding",
    }
)


@dataclass(frozen=True, slots=True)
class DecisionInputs:
    signal_long: bool
    observed_qty: Decimal
    cash: Decimal
    sizing_price: Decimal
    fractionable: bool


@dataclass(frozen=True, slots=True)
class DecisionSizing:
    signal_long: bool
    observed_qty: Decimal
    target_qty: Decimal
    delta_qty: Decimal
    order_side: OrderSide | None
    order_qty: Decimal | None
    sizing_price: Decimal


def build_client_order_id(
    *,
    deployment_id: uuid.UUID,
    as_of_session: date,
    symbol: str,
    decision_id: uuid.UUID,
) -> str:
    payload = f"{deployment_id}|{as_of_session}|{symbol.upper()}|{decision_id}"
    return hashlib.sha256(payload.encode()).hexdigest()[:48]


def map_provider_order_status(provider_status: str) -> BrokerOrderStatus:
    normalized = provider_status.lower()
    if normalized == "partially_filled":
        return "partially_filled"
    if normalized == "filled":
        return "filled"
    if normalized == "rejected":
        return "rejected"
    if normalized in {"canceled", "cancelled", "expired", "replaced"}:
        return "cancelled"
    if normalized in NON_TERMINAL_PROVIDER_STATUSES:
        return "submitted"
    return "unknown"


def is_terminal_order_status(status: BrokerOrderStatus) -> bool:
    return status in TERMINAL_ORDER_STATUSES


def _round_qty(qty: Decimal, *, fractionable: bool) -> Decimal:
    if fractionable:
        return qty.quantize(Decimal("0.00000001"))
    return qty.to_integral_value(rounding=ROUND_DOWN)


def compute_decision_sizing(inputs: DecisionInputs) -> DecisionSizing:
    if inputs.sizing_price <= 0:
        raise ValueError("sizing price must be positive")

    if inputs.signal_long and inputs.observed_qty == 0:
        raw_qty = inputs.cash / inputs.sizing_price
        order_qty = _round_qty(raw_qty, fractionable=inputs.fractionable)
        if order_qty <= 0:
            return DecisionSizing(
                signal_long=inputs.signal_long,
                observed_qty=inputs.observed_qty,
                target_qty=Decimal("0"),
                delta_qty=Decimal("0"),
                order_side=None,
                order_qty=None,
                sizing_price=inputs.sizing_price,
            )
        return DecisionSizing(
            signal_long=inputs.signal_long,
            observed_qty=inputs.observed_qty,
            target_qty=order_qty,
            delta_qty=order_qty,
            order_side="buy",
            order_qty=order_qty,
            sizing_price=inputs.sizing_price,
        )

    if not inputs.signal_long and inputs.observed_qty > 0:
        order_qty = inputs.observed_qty
        return DecisionSizing(
            signal_long=inputs.signal_long,
            observed_qty=inputs.observed_qty,
            target_qty=Decimal("0"),
            delta_qty=-order_qty,
            order_side="sell",
            order_qty=order_qty,
            sizing_price=inputs.sizing_price,
        )

    target_qty = inputs.observed_qty if inputs.signal_long else Decimal("0")
    return DecisionSizing(
        signal_long=inputs.signal_long,
        observed_qty=inputs.observed_qty,
        target_qty=target_qty,
        delta_qty=Decimal("0"),
        order_side=None,
        order_qty=None,
        sizing_price=inputs.sizing_price,
    )


def spy_position_qty(positions: tuple[BrokerPosition, ...]) -> Decimal:
    qty = Decimal("0")
    for position in positions:
        if position.symbol.upper() != "SPY":
            continue
        side = position.side.lower()
        if side not in {"long", ""}:
            raise ValueError("non-long SPY position is not supported")
        qty += position.qty
    return qty


def validate_release_snapshot(snapshot: ReleaseSnapshot) -> None:
    if snapshot.symbol.upper() != "SPY":
        raise ValueError("only SPY deployments are supported")
    if snapshot.strategy_name not in SUPPORTED_STRATEGIES:
        raise ValueError("unsupported strategy for paper deployment")
    BuiltinStrategyRegistry().build(snapshot.strategy_name, snapshot.parameters)


def derive_reconciliation_status(
    *,
    expected_qty: Decimal,
    broker_qty: Decimal,
    has_unresolved_orders: bool,
) -> ReconciliationStatus:
    if has_unresolved_orders:
        return "unresolved_order"
    if broker_qty != expected_qty:
        return "position_drift"
    return "clean"


def apply_fill_to_expected_qty(
    *,
    expected_qty: Decimal,
    side: OrderSide,
    filled_qty: Decimal,
) -> Decimal:
    if side == "buy":
        return expected_qty + filled_qty
    return expected_qty - filled_qty


def evaluate_pre_trade_gates(
    *,
    trading_mode: str,
    deployment_state: str,
    release_state: str,
    reconciliation_status: ReconciliationStatus,
    market_open: bool,
    asset_tradable: bool,
    account_blocked: bool,
    order_qty: Decimal | None,
) -> NoTradeReason | None:
    if trading_mode == "disabled":
        return "trading_disabled"
    if deployment_state != "active":
        return "paused"
    if release_state != "approved_for_paper":
        return "release_not_approved"
    if reconciliation_status == "unresolved_order":
        return "unresolved_order"
    if reconciliation_status == "position_drift":
        return "position_drift"
    if not market_open:
        return "market_closed"
    if not asset_tradable:
        return "spy_not_tradable"
    if account_blocked:
        return "account_blocked"
    if order_qty is None:
        return "no_delta"
    return None
