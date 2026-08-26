from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest

from trading_system.domain.broker import BrokerPosition, PaperMarketOrderRequest
from trading_system.domain.paper_trading import (
    DecisionInputs,
    apply_fill_to_expected_qty,
    build_client_order_id,
    compute_decision_sizing,
    derive_reconciliation_status,
    is_terminal_order_status,
    map_provider_order_status,
    spy_position_qty,
)
from trading_system.infrastructure.broker import FakeBrokerGateway


def test_build_client_order_id_is_stable_and_short() -> None:
    deployment_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    decision_id = uuid.UUID("22222222-2222-2222-2222-222222222222")
    as_of = date(2026, 1, 15)
    first = build_client_order_id(
        deployment_id=deployment_id,
        as_of_session=as_of,
        symbol="SPY",
        decision_id=decision_id,
    )
    second = build_client_order_id(
        deployment_id=deployment_id,
        as_of_session=as_of,
        symbol="spy",
        decision_id=decision_id,
    )
    assert first == second
    assert len(first) == 48


def test_compute_decision_sizing_buy_all_in() -> None:
    sizing = compute_decision_sizing(
        DecisionInputs(
            signal_long=True,
            observed_qty=Decimal("0"),
            cash=Decimal("100000"),
            sizing_price=Decimal("500"),
            fractionable=True,
        )
    )
    assert sizing.order_side == "buy"
    assert sizing.order_qty == Decimal("200")
    assert sizing.delta_qty == Decimal("200")


def test_compute_decision_sizing_sell_all_out() -> None:
    sizing = compute_decision_sizing(
        DecisionInputs(
            signal_long=False,
            observed_qty=Decimal("10.5"),
            cash=Decimal("100000"),
            sizing_price=Decimal("500"),
            fractionable=True,
        )
    )
    assert sizing.order_side == "sell"
    assert sizing.order_qty == Decimal("10.5")
    assert sizing.delta_qty == Decimal("-10.5")


def test_compute_decision_sizing_no_trade_when_already_aligned() -> None:
    sizing = compute_decision_sizing(
        DecisionInputs(
            signal_long=True,
            observed_qty=Decimal("10"),
            cash=Decimal("100000"),
            sizing_price=Decimal("500"),
            fractionable=True,
        )
    )
    assert sizing.order_side is None
    assert sizing.order_qty is None
    assert sizing.delta_qty == Decimal("0")


def test_map_provider_order_statuses() -> None:
    assert map_provider_order_status("new") == "submitted"
    assert map_provider_order_status("partially_filled") == "partially_filled"
    assert map_provider_order_status("filled") == "filled"
    assert map_provider_order_status("rejected") == "rejected"
    assert map_provider_order_status("canceled") == "cancelled"
    assert map_provider_order_status("weird") == "unknown"


def test_is_terminal_order_status() -> None:
    assert is_terminal_order_status("filled")
    assert is_terminal_order_status("rejected")
    assert not is_terminal_order_status("submitted")


def test_spy_position_qty_rejects_short() -> None:
    with pytest.raises(ValueError, match="non-long"):
        spy_position_qty(
            (
                BrokerPosition(
                    symbol="SPY",
                    side="short",
                    qty=Decimal("1"),
                    avg_entry_price=None,
                    current_price=None,
                    market_value=None,
                    unrealized_pl=None,
                ),
            )
        )


def test_derive_reconciliation_status() -> None:
    assert (
        derive_reconciliation_status(
            expected_qty=Decimal("10"),
            broker_qty=Decimal("10"),
            has_unresolved_orders=False,
        )
        == "clean"
    )
    assert (
        derive_reconciliation_status(
            expected_qty=Decimal("10"),
            broker_qty=Decimal("9"),
            has_unresolved_orders=False,
        )
        == "position_drift"
    )
    assert (
        derive_reconciliation_status(
            expected_qty=Decimal("10"),
            broker_qty=Decimal("10"),
            has_unresolved_orders=True,
        )
        == "unresolved_order"
    )


def test_apply_fill_to_expected_qty() -> None:
    assert apply_fill_to_expected_qty(
        expected_qty=Decimal("0"),
        side="buy",
        filled_qty=Decimal("10.5"),
    ) == Decimal("10.5")
    assert apply_fill_to_expected_qty(
        expected_qty=Decimal("10.5"),
        side="sell",
        filled_qty=Decimal("10.5"),
    ) == Decimal("0")


def test_fake_broker_submit_is_idempotent() -> None:
    gateway = FakeBrokerGateway(positions=())
    request = PaperMarketOrderRequest(
        symbol="SPY",
        qty=Decimal("10"),
        side="buy",
        client_order_id="client-abc",
    )
    first = gateway.submit_paper_market_order(request)
    second = gateway.submit_paper_market_order(request)
    assert gateway.submit_call_count == 2
    assert first.id == second.id
    assert first.status == "filled"


def test_fake_broker_timeout_records_order_without_returning() -> None:
    gateway = FakeBrokerGateway(
        positions=(),
        timeout_client_order_ids=frozenset({"timeout-order"}),
    )
    request = PaperMarketOrderRequest(
        symbol="SPY",
        qty=Decimal("5"),
        side="buy",
        client_order_id="timeout-order",
    )
    with pytest.raises(Exception, match="timeout"):
        gateway.submit_paper_market_order(request)
    recovered = gateway.get_order_by_client_id("timeout-order")
    assert recovered is not None
    assert recovered.status == "new"


def test_fake_broker_reconcile_partial_and_terminal_states() -> None:
    gateway = FakeBrokerGateway(positions=())
    client_order_id = "partial-order"
    gateway.submit_paper_market_order(
        PaperMarketOrderRequest(
            symbol="SPY",
            qty=Decimal("10"),
            side="buy",
            client_order_id=client_order_id,
        )
    )
    gateway.set_order_status(
        client_order_id,
        provider_status="partially_filled",
        filled_qty=Decimal("4"),
        filled_avg_price=Decimal("450"),
    )
    partial = gateway.get_order_by_client_id(client_order_id)
    assert partial is not None
    assert partial.status == "partially_filled"
    assert partial.filled_qty == Decimal("4")

    gateway.set_order_status(
        client_order_id,
        provider_status="rejected",
        filled_qty=Decimal("0"),
    )
    rejected = gateway.get_order_by_client_id(client_order_id)
    assert rejected is not None
    assert rejected.status == "rejected"


def test_fake_broker_position_drift_helper() -> None:
    gateway = FakeBrokerGateway(positions=())
    gateway.set_positions(
        (
            BrokerPosition(
                symbol="SPY",
                side="long",
                qty=Decimal("99"),
                avg_entry_price=Decimal("450"),
                current_price=Decimal("455"),
                market_value=Decimal("45045"),
                unrealized_pl=Decimal("495"),
            ),
        )
    )
    assert spy_position_qty(gateway.list_positions()) == Decimal("99")
