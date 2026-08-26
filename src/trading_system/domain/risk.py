from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from trading_system.domain.broker import BrokerPosition
from trading_system.domain.paper_trading import ReconciliationStatus

KillSwitchState = Literal["engaged", "disengaged"]
KillSwitchAction = Literal["engage", "disengage"]
RiskEvaluationPurpose = Literal["paper_submit", "emergency_flatten"]
FlattenPreviewState = Literal["previewed", "confirmed", "expired", "failed"]

RULE_NAMES: tuple[str, ...] = (
    "spy_only",
    "long_cash_only",
    "max_position_notional",
    "max_order_notional",
    "max_pct_account_equity",
    "buying_power_sufficiency",
    "max_daily_turnover",
    "data_freshness",
    "market_session_validity",
    "no_unresolved_order",
    "no_position_drift",
)

KILL_SWITCH_TRANSITIONS: dict[
    tuple[KillSwitchState, KillSwitchAction], KillSwitchState
] = {
    ("disengaged", "engage"): "engaged",
    ("engaged", "disengage"): "disengaged",
}


@dataclass(frozen=True, slots=True)
class RiskPolicySnapshot:
    max_position_notional: Decimal
    max_order_notional: Decimal
    max_pct_account_equity: Decimal
    max_daily_turnover: Decimal
    max_bar_age_sessions: int


DEFAULT_RISK_POLICY = RiskPolicySnapshot(
    max_position_notional=Decimal("1000000"),
    max_order_notional=Decimal("1000000"),
    max_pct_account_equity=Decimal("1.00"),
    max_daily_turnover=Decimal("2.00"),
    max_bar_age_sessions=1,
)


@dataclass(frozen=True, slots=True)
class RiskRuleResult:
    name: str
    passed: bool
    message: str


@dataclass(frozen=True, slots=True)
class RiskEvaluationResult:
    authorized: bool
    rules: tuple[RiskRuleResult, ...]


@dataclass(frozen=True, slots=True)
class RiskEvaluationContext:
    symbol: str
    order_side: Literal["buy", "sell"] | None
    order_qty: Decimal | None
    sizing_price: Decimal
    observed_qty: Decimal
    target_qty: Decimal
    account_equity: Decimal | None
    buying_power: Decimal | None
    reconciliation_status: ReconciliationStatus
    market_open: bool | None
    asset_tradable: bool | None
    as_of_session: date
    last_bar_session: date | None
    positions: tuple[BrokerPosition, ...] | None
    broker_available: bool


def build_flatten_client_order_id(
    *,
    deployment_id: uuid.UUID,
    preview_id: uuid.UUID,
) -> str:
    payload = f"flatten|{deployment_id}|{preview_id}"
    return hashlib.sha256(payload.encode()).hexdigest()[:48]


def transition_kill_switch(
    current: KillSwitchState, action: KillSwitchAction
) -> KillSwitchState | None:
    return KILL_SWITCH_TRANSITIONS.get((current, action))


def _position_notional(qty: Decimal, price: Decimal) -> Decimal:
    return (abs(qty * price)).quantize(Decimal("0.01"))


def _fail(name: str, message: str) -> RiskRuleResult:
    return RiskRuleResult(name=name, passed=False, message=message)


def _pass(name: str, message: str = "ok") -> RiskRuleResult:
    return RiskRuleResult(name=name, passed=True, message=message)


def evaluate_risk(
    policy: RiskPolicySnapshot,
    context: RiskEvaluationContext,
) -> RiskEvaluationResult:
    rules: list[RiskRuleResult] = []

    if context.symbol.upper() != "SPY":
        rules.append(_fail("spy_only", "only SPY is supported"))
    else:
        rules.append(_pass("spy_only"))

    if context.positions is None:
        rules.append(_fail("long_cash_only", "broker positions unavailable"))
    else:
        try:
            for position in context.positions:
                if position.symbol.upper() != "SPY":
                    rules.append(
                        _fail("long_cash_only", f"non-SPY position: {position.symbol}")
                    )
                    break
                side = position.side.lower()
                if side not in {"long", ""}:
                    rules.append(_fail("long_cash_only", "non-long position"))
                    break
            else:
                rules.append(_pass("long_cash_only"))
        except ValueError as exc:
            rules.append(_fail("long_cash_only", str(exc)))

    if context.account_equity is None:
        rules.append(_fail("max_position_notional", "account equity unavailable"))
    else:
        position_notional = _position_notional(context.target_qty, context.sizing_price)
        if position_notional > policy.max_position_notional:
            rules.append(
                _fail(
                    "max_position_notional",
                    f"target notional {position_notional} exceeds limit",
                )
            )
        else:
            rules.append(_pass("max_position_notional"))

    if context.order_qty is None or context.order_side is None:
        rules.append(_pass("max_order_notional", "no order"))
        rules.append(_pass("max_pct_account_equity", "no order"))
        rules.append(_pass("buying_power_sufficiency", "no order"))
        rules.append(_pass("max_daily_turnover", "no order"))
    else:
        order_notional = _position_notional(context.order_qty, context.sizing_price)
        if order_notional > policy.max_order_notional:
            rules.append(
                _fail(
                    "max_order_notional",
                    f"order notional {order_notional} exceeds limit",
                )
            )
        else:
            rules.append(_pass("max_order_notional"))

        if context.account_equity is None:
            rules.append(_fail("max_pct_account_equity", "account equity unavailable"))
        elif context.account_equity <= 0:
            rules.append(_fail("max_pct_account_equity", "account equity is zero"))
        else:
            pct = (order_notional / context.account_equity).quantize(Decimal("0.0001"))
            if pct > policy.max_pct_account_equity:
                rules.append(
                    _fail(
                        "max_pct_account_equity",
                        f"order uses {pct:.4f} of equity, limit {policy.max_pct_account_equity}",
                    )
                )
            else:
                rules.append(_pass("max_pct_account_equity"))

        if context.order_side == "buy":
            if context.buying_power is None:
                rules.append(
                    _fail("buying_power_sufficiency", "buying power unavailable")
                )
            elif order_notional > context.buying_power:
                rules.append(
                    _fail(
                        "buying_power_sufficiency",
                        f"order notional {order_notional} exceeds buying power",
                    )
                )
            else:
                rules.append(_pass("buying_power_sufficiency"))
        else:
            rules.append(_pass("buying_power_sufficiency", "sell order"))

        if context.account_equity is None:
            rules.append(_fail("max_daily_turnover", "account equity unavailable"))
        elif context.account_equity <= 0:
            rules.append(_fail("max_daily_turnover", "account equity is zero"))
        else:
            turnover = (order_notional / context.account_equity).quantize(
                Decimal("0.0001")
            )
            if turnover > policy.max_daily_turnover:
                rules.append(
                    _fail(
                        "max_daily_turnover",
                        f"turnover {turnover:.4f} exceeds limit",
                    )
                )
            else:
                rules.append(_pass("max_daily_turnover"))

    if context.last_bar_session is None:
        rules.append(_fail("data_freshness", "last bar session unavailable"))
    else:
        age = (context.as_of_session - context.last_bar_session).days
        if age > policy.max_bar_age_sessions:
            rules.append(
                _fail(
                    "data_freshness",
                    f"bar age {age} sessions exceeds limit {policy.max_bar_age_sessions}",
                )
            )
        else:
            rules.append(_pass("data_freshness"))

    if context.market_open is None:
        rules.append(_fail("market_session_validity", "market clock unavailable"))
    elif not context.market_open:
        rules.append(_fail("market_session_validity", "market is closed"))
    elif context.asset_tradable is None:
        rules.append(_fail("market_session_validity", "asset tradability unavailable"))
    elif not context.asset_tradable:
        rules.append(_fail("market_session_validity", "SPY is not tradable"))
    else:
        rules.append(_pass("market_session_validity"))

    if context.reconciliation_status == "unresolved_order":
        rules.append(_fail("no_unresolved_order", "unresolved broker order"))
    else:
        rules.append(_pass("no_unresolved_order"))

    if context.reconciliation_status == "position_drift":
        rules.append(_fail("no_position_drift", "position drift detected"))
    else:
        rules.append(_pass("no_position_drift"))

    if not context.broker_available:
        rules = [
            _fail(rule.name, "broker unavailable during evaluation")
            if rule.passed
            else rule
            for rule in rules
        ]

    rule_names = {rule.name for rule in rules}
    for name in RULE_NAMES:
        if name not in rule_names:
            rules.append(_fail(name, "rule not evaluated"))

    authorized = all(rule.passed for rule in rules)
    return RiskEvaluationResult(authorized=authorized, rules=tuple(rules))
