from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from zoneinfo import ZoneInfo

import requests
from alpaca.common.exceptions import APIError
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.models import Asset, Calendar, Clock, Order, Position, TradeAccount
from alpaca.trading.requests import (
    GetCalendarRequest,
    GetOrdersRequest,
    MarketOrderRequest,
)

from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerAccount,
    BrokerAsset,
    BrokerDisabled,
    BrokerGateway,
    BrokerOrder,
    BrokerPosition,
    BrokerUnavailable,
    BrokerUnavailableCode,
    MarketClock,
    MarketSession,
    PaperMarketOrderRequest,
)
from trading_system.domain.paper_trading import (
    is_terminal_order_status,
    map_provider_order_status,
)
from trading_system.infrastructure.timed_broker import TimedBrokerGateway

NEW_YORK = ZoneInfo("America/New_York")
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0
STATUS_ASSET_SYMBOL = "SPY"

BROKER_WRITE_METHODS = frozenset(
    {
        "submit_order",
        "replace_order_by_id",
        "cancel_orders",
        "cancel_order_by_id",
        "close_all_positions",
        "close_position",
        "exercise_options_position",
        "set_account_configurations",
    }
)


def _enum_value(value: object) -> str:
    enum_value = getattr(value, "value", value)
    return str(enum_value)


def _parse_decimal(value: object) -> Decimal:
    if value is None:
        raise ValueError("missing decimal value")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid decimal value") from exc


def _optional_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return _parse_decimal(value)


def _configure_session_timeout(client: TradingClient, timeout_seconds: float) -> None:
    session = client._session
    original_request = session.request

    def request_with_timeout(*args: Any, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", timeout_seconds)
        return original_request(*args, **kwargs)

    session.request = request_with_timeout  # type: ignore[method-assign]


def _classify_request_error(exc: Exception) -> BrokerUnavailableCode:
    if isinstance(exc, requests.Timeout):
        return "timeout"
    if isinstance(exc, APIError):
        status_code = exc.status_code
        if status_code in {401, 403}:
            return "authentication_failed"
        if status_code == 429:
            return "rate_limited"
        return "provider_error"
    if isinstance(exc, (requests.ConnectionError, requests.RequestException)):
        return "provider_error"
    if isinstance(exc, (ValueError, TypeError, AttributeError)):
        return "malformed_response"
    return "provider_error"


def _map_account(value: TradeAccount) -> BrokerAccount:
    return BrokerAccount(
        status=_enum_value(value.status),
        currency=str(value.currency),
        cash=_parse_decimal(value.cash),
        equity=_parse_decimal(value.equity),
        buying_power=_parse_decimal(value.buying_power),
        trading_blocked=bool(value.trading_blocked),
        account_blocked=bool(value.account_blocked),
        shorting_enabled=bool(value.shorting_enabled),
        pattern_day_trader=value.pattern_day_trader,
        multiplier=str(value.multiplier),
    )


def _map_clock(value: Clock) -> MarketClock:
    return MarketClock(
        timestamp=value.timestamp,
        is_open=bool(value.is_open),
        next_open=value.next_open,
        next_close=value.next_close,
    )


def _map_session(value: Calendar) -> MarketSession:
    return MarketSession(
        session_date=value.date,
        open=value.open,
        close=value.close,
    )


def _map_asset(value: Asset) -> BrokerAsset:
    return BrokerAsset(
        symbol=str(value.symbol),
        status=_enum_value(value.status),
        tradable=bool(value.tradable),
        fractionable=bool(value.fractionable),
        shortable=bool(value.shortable),
        marginable=bool(value.marginable),
        asset_class=_enum_value(value.asset_class),
        exchange=str(value.exchange),
    )


def _map_position(value: Position) -> BrokerPosition:
    return BrokerPosition(
        symbol=str(value.symbol),
        side=_enum_value(value.side),
        qty=_parse_decimal(value.qty),
        avg_entry_price=_optional_decimal(value.avg_entry_price),
        current_price=_optional_decimal(value.current_price),
        market_value=_optional_decimal(value.market_value),
        unrealized_pl=_optional_decimal(value.unrealized_pl),
    )


def _map_order(value: Order) -> BrokerOrder:
    return BrokerOrder(
        id=str(value.id),
        client_order_id=value.client_order_id,
        symbol=str(value.symbol),
        side=_enum_value(value.side),
        qty=_optional_decimal(value.qty),
        filled_qty=_parse_decimal(value.filled_qty or "0"),
        status=_enum_value(value.status),
        order_type=_enum_value(value.type),
        submitted_at=value.submitted_at,
        filled_at=value.filled_at,
        filled_avg_price=_optional_decimal(value.filled_avg_price),
        limit_price=_optional_decimal(value.limit_price),
        stop_price=_optional_decimal(value.stop_price),
    )


class DisabledBrokerGateway:
    def get_account(self) -> BrokerAccount:
        raise BrokerDisabled

    def get_clock(self) -> MarketClock:
        raise BrokerDisabled

    def get_calendar(self, start: date, end: date) -> tuple[MarketSession, ...]:
        raise BrokerDisabled

    def get_asset(self, symbol: str) -> BrokerAsset:
        raise BrokerDisabled

    def list_positions(self) -> tuple[BrokerPosition, ...]:
        raise BrokerDisabled

    def list_orders(self) -> tuple[BrokerOrder, ...]:
        raise BrokerDisabled

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        raise BrokerDisabled

    def submit_paper_market_order(
        self, request: PaperMarketOrderRequest
    ) -> BrokerOrder:
        raise BrokerDisabled

    def cancel_paper_order(self, broker_order_id: str) -> None:
        raise BrokerDisabled


class FakeBrokerGateway:
    def __init__(
        self,
        *,
        account: BrokerAccount | None = None,
        clock: MarketClock | None = None,
        calendar: tuple[MarketSession, ...] | None = None,
        asset: BrokerAsset | None = None,
        positions: tuple[BrokerPosition, ...] | None = None,
        orders: tuple[BrokerOrder, ...] | None = None,
        failures: dict[str, BrokerUnavailableCode] | None = None,
        timeout_client_order_ids: frozenset[str] | None = None,
        fill_price: Decimal | None = None,
        crash_on_call: dict[str, int] | None = None,
    ) -> None:
        self._account = account or _default_account()
        self._clock = clock or _default_clock()
        self._calendar = calendar or _default_calendar(self._clock)
        self._asset = asset or _default_asset()
        self._positions = list(
            positions if positions is not None else _default_positions()
        )
        initial_orders = orders if orders is not None else _default_orders()
        self._orders = {
            order.client_order_id: order
            for order in initial_orders
            if order.client_order_id is not None
        }
        self._failures = failures or {}
        self._timeout_client_order_ids = timeout_client_order_ids or frozenset()
        self._fill_price = fill_price or Decimal("450.00")
        self._crash_on_call = crash_on_call or {}
        self.call_counts: dict[str, int] = {}
        self.submit_call_count = 0
        self.cancel_call_count = 0

    def get_account(self) -> BrokerAccount:
        self._maybe_fail("get_account")
        return self._account

    def get_clock(self) -> MarketClock:
        self._maybe_fail("get_clock")
        return self._clock

    def get_calendar(self, start: date, end: date) -> tuple[MarketSession, ...]:
        self._maybe_fail("get_calendar")
        return tuple(
            session
            for session in self._calendar
            if start <= session.session_date <= end
        )

    def get_asset(self, symbol: str) -> BrokerAsset:
        self._maybe_fail("get_asset")
        if symbol.upper() != self._asset.symbol:
            raise BrokerUnavailable("provider_error")
        return self._asset

    def list_positions(self) -> tuple[BrokerPosition, ...]:
        self._maybe_fail("list_positions")
        return tuple(self._positions)

    def list_orders(self) -> tuple[BrokerOrder, ...]:
        self._maybe_fail("list_orders")
        return tuple(self._orders.values())

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        self._maybe_fail("get_order_by_client_id")
        return self._orders.get(client_order_id)

    def submit_paper_market_order(
        self, request: PaperMarketOrderRequest
    ) -> BrokerOrder:
        self._maybe_fail("submit_paper_market_order")
        self.submit_call_count += 1
        if request.client_order_id in self._orders:
            return self._orders[request.client_order_id]
        order_id = str(uuid.uuid4())
        now = datetime.now(UTC)
        order = BrokerOrder(
            id=order_id,
            client_order_id=request.client_order_id,
            symbol=request.symbol.upper(),
            side=request.side,
            qty=request.qty,
            filled_qty=Decimal("0"),
            status="new",
            order_type="market",
            submitted_at=now,
            filled_at=None,
            filled_avg_price=None,
            limit_price=None,
            stop_price=None,
        )
        self._orders[request.client_order_id] = order
        if request.client_order_id in self._timeout_client_order_ids:
            raise BrokerUnavailable("timeout")
        return self._fill_order(request.client_order_id)

    def cancel_paper_order(self, broker_order_id: str) -> None:
        self._maybe_fail("cancel_paper_order")
        self.cancel_call_count += 1
        for client_order_id, order in self._orders.items():
            if order.id != broker_order_id:
                continue
            if is_terminal_order_status(map_provider_order_status(order.status)):
                return
            self.set_order_status(client_order_id, provider_status="canceled")
            return
        raise BrokerUnavailable("provider_error")

    def set_order_status(
        self,
        client_order_id: str,
        *,
        provider_status: str,
        filled_qty: Decimal | None = None,
        filled_avg_price: Decimal | None = None,
    ) -> BrokerOrder:
        order = self._orders[client_order_id]
        mapped = map_provider_order_status(provider_status)
        updated = BrokerOrder(
            id=order.id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            filled_qty=filled_qty if filled_qty is not None else order.filled_qty,
            status=mapped,
            order_type=order.order_type,
            submitted_at=order.submitted_at,
            filled_at=datetime.now(UTC) if mapped == "filled" else order.filled_at,
            filled_avg_price=(
                filled_avg_price
                if filled_avg_price is not None
                else order.filled_avg_price
            ),
            limit_price=order.limit_price,
            stop_price=order.stop_price,
        )
        self._orders[client_order_id] = updated
        if mapped == "filled" and updated.qty is not None:
            self._apply_fill(updated)
        return updated

    def set_positions(self, positions: tuple[BrokerPosition, ...]) -> None:
        self._positions = list(positions)

    def set_clock(self, clock: MarketClock) -> None:
        self._clock = clock

    def set_calendar(self, calendar: tuple[MarketSession, ...]) -> None:
        self._calendar = calendar

    def _fill_order(self, client_order_id: str) -> BrokerOrder:
        order = self._orders[client_order_id]
        filled = BrokerOrder(
            id=order.id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            filled_qty=order.qty or Decimal("0"),
            status="filled",
            order_type=order.order_type,
            submitted_at=order.submitted_at,
            filled_at=datetime.now(UTC),
            filled_avg_price=self._fill_price,
            limit_price=order.limit_price,
            stop_price=order.stop_price,
        )
        self._orders[client_order_id] = filled
        self._apply_fill(filled)
        return filled

    def _apply_fill(self, order: BrokerOrder) -> None:
        if order.qty is None or order.filled_qty <= 0:
            return
        spy_index = next(
            (index for index, pos in enumerate(self._positions) if pos.symbol == "SPY"),
            None,
        )
        current_qty = (
            self._positions[spy_index].qty if spy_index is not None else Decimal("0")
        )
        if order.side == "buy":
            new_qty = current_qty + order.filled_qty
            if self._account.cash > 0 and order.filled_avg_price:
                notional = order.filled_qty * order.filled_avg_price
                self._account = BrokerAccount(
                    status=self._account.status,
                    currency=self._account.currency,
                    cash=self._account.cash - notional,
                    equity=self._account.equity,
                    buying_power=self._account.buying_power,
                    trading_blocked=self._account.trading_blocked,
                    account_blocked=self._account.account_blocked,
                    shorting_enabled=self._account.shorting_enabled,
                    pattern_day_trader=self._account.pattern_day_trader,
                    multiplier=self._account.multiplier,
                )
        else:
            new_qty = current_qty - order.filled_qty
            if order.filled_avg_price:
                notional = order.filled_qty * order.filled_avg_price
                self._account = BrokerAccount(
                    status=self._account.status,
                    currency=self._account.currency,
                    cash=self._account.cash + notional,
                    equity=self._account.equity,
                    buying_power=self._account.buying_power,
                    trading_blocked=self._account.trading_blocked,
                    account_blocked=self._account.account_blocked,
                    shorting_enabled=self._account.shorting_enabled,
                    pattern_day_trader=self._account.pattern_day_trader,
                    multiplier=self._account.multiplier,
                )
        if new_qty <= 0:
            if spy_index is not None:
                self._positions.pop(spy_index)
            return
        position = BrokerPosition(
            symbol="SPY",
            side="long",
            qty=new_qty,
            avg_entry_price=order.filled_avg_price,
            current_price=self._fill_price,
            market_value=new_qty * self._fill_price,
            unrealized_pl=Decimal("0"),
        )
        if spy_index is None:
            self._positions.append(position)
        else:
            self._positions[spy_index] = position

    def _maybe_fail(self, operation: str) -> None:
        self.call_counts[operation] = self.call_counts.get(operation, 0) + 1
        crash_at = self._crash_on_call.get(operation)
        if crash_at is not None and self.call_counts[operation] == crash_at:
            raise RuntimeError("injected crash")
        code = self._failures.get(operation)
        if code is not None:
            raise BrokerUnavailable(code)


class AlpacaPaperBroker:
    def __init__(
        self,
        api_key: str,
        secret_key: str,
        *,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        client_factory: Callable[[str, str], TradingClient] | None = None,
    ) -> None:
        if not api_key or not secret_key:
            raise ValueError("Alpaca paper credentials are not configured")
        factory = client_factory or (
            lambda key, secret: TradingClient(key, secret, paper=True)
        )
        self._client = factory(api_key, secret_key)
        _configure_session_timeout(self._client, request_timeout_seconds)

    def get_account(self) -> BrokerAccount:
        try:
            account = cast(TradeAccount, self._execute(self._client.get_account))
            return _map_account(account)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def get_clock(self) -> MarketClock:
        try:
            clock = cast(Clock, self._execute(self._client.get_clock))
            return _map_clock(clock)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def get_calendar(self, start: date, end: date) -> tuple[MarketSession, ...]:
        request = GetCalendarRequest(start=start, end=end)
        try:
            sessions = cast(
                list[Calendar],
                self._execute(self._client.get_calendar, request),
            )
            return tuple(_map_session(session) for session in sessions)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def get_asset(self, symbol: str) -> BrokerAsset:
        try:
            asset = cast(Asset, self._execute(self._client.get_asset, symbol))
            return _map_asset(asset)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def list_positions(self) -> tuple[BrokerPosition, ...]:
        try:
            positions = cast(
                list[Position],
                self._execute(self._client.get_all_positions),
            )
            return tuple(_map_position(position) for position in positions)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def list_orders(self) -> tuple[BrokerOrder, ...]:
        request = GetOrdersRequest(status=QueryOrderStatus.ALL)
        try:
            orders = cast(
                list[Order],
                self._execute(self._client.get_orders, request),
            )
            return tuple(_map_order(order) for order in orders)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        try:
            order = cast(
                Order,
                self._client.get_order_by_client_id(client_order_id),
            )
            return _map_order(order)
        except APIError as exc:
            if exc.status_code == 404:
                return None
            raise BrokerUnavailable(_classify_request_error(exc)) from exc
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc
        except Exception as exc:
            raise BrokerUnavailable(_classify_request_error(exc)) from exc

    def submit_paper_market_order(
        self, request: PaperMarketOrderRequest
    ) -> BrokerOrder:
        side = OrderSide.BUY if request.side == "buy" else OrderSide.SELL
        order_request = MarketOrderRequest(
            symbol=request.symbol.upper(),
            qty=float(request.qty),
            side=side,
            time_in_force=TimeInForce.DAY,
            extended_hours=False,
            client_order_id=request.client_order_id,
        )
        try:
            order = cast(
                Order,
                self._execute(self._client.submit_order, order_request),
            )
            return _map_order(order)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def cancel_paper_order(self, broker_order_id: str) -> None:
        try:
            self._execute(self._client.cancel_order_by_id, broker_order_id)
        except ValueError as exc:
            raise BrokerUnavailable("malformed_response") from exc

    def _execute[T](self, operation: Callable[..., T], *args: Any) -> T:
        try:
            return operation(*args)
        except BrokerUnavailable:
            raise
        except Exception as exc:
            raise BrokerUnavailable(_classify_request_error(exc)) from exc


def calendar_window(clock: MarketClock) -> tuple[date, date]:
    execution_date = clock.timestamp.astimezone(NEW_YORK).date()
    start = execution_date - timedelta(days=14)
    end = clock.next_close.astimezone(NEW_YORK).date()
    return start, end


def build_broker_gateway(settings: Settings) -> BrokerGateway:
    if settings.trading_mode == "disabled":
        inner: BrokerGateway = DisabledBrokerGateway()
    else:
        assert settings.alpaca_paper_api_key is not None
        assert settings.alpaca_paper_secret_key is not None
        inner = AlpacaPaperBroker(
            api_key=settings.alpaca_paper_api_key.get_secret_value(),
            secret_key=settings.alpaca_paper_secret_key.get_secret_value(),
        )
    return TimedBrokerGateway(inner)


def _default_account() -> BrokerAccount:
    return BrokerAccount(
        status="ACTIVE",
        currency="USD",
        cash=Decimal("100000.00"),
        equity=Decimal("100250.50"),
        buying_power=Decimal("200000.00"),
        trading_blocked=False,
        account_blocked=False,
        shorting_enabled=False,
        pattern_day_trader=False,
        multiplier="1",
    )


def _default_clock() -> MarketClock:
    timestamp = datetime(2026, 1, 15, 14, 30, tzinfo=UTC)
    return MarketClock(
        timestamp=timestamp,
        is_open=True,
        next_open=datetime(2026, 1, 16, 14, 30, tzinfo=UTC),
        next_close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
    )


def _default_calendar(clock: MarketClock) -> tuple[MarketSession, ...]:
    session_date = clock.timestamp.astimezone(NEW_YORK).date()
    return (
        MarketSession(
            session_date=session_date,
            open=clock.timestamp,
            close=clock.next_close,
        ),
    )


def _default_asset() -> BrokerAsset:
    return BrokerAsset(
        symbol=STATUS_ASSET_SYMBOL,
        status="active",
        tradable=True,
        fractionable=True,
        shortable=True,
        marginable=True,
        asset_class="us_equity",
        exchange="ARCA",
    )


def _default_positions() -> tuple[BrokerPosition, ...]:
    return (
        BrokerPosition(
            symbol=STATUS_ASSET_SYMBOL,
            side="long",
            qty=Decimal("10.5"),
            avg_entry_price=Decimal("450.25"),
            current_price=Decimal("455.00"),
            market_value=Decimal("4777.50"),
            unrealized_pl=Decimal("49.88"),
        ),
    )


def _default_orders() -> tuple[BrokerOrder, ...]:
    return (
        BrokerOrder(
            id="00000000-0000-0000-0000-000000000001",
            client_order_id="smoke-order-1",
            symbol=STATUS_ASSET_SYMBOL,
            side="buy",
            qty=Decimal("10.5"),
            filled_qty=Decimal("10.5"),
            status="filled",
            order_type="market",
            submitted_at=datetime(2026, 1, 14, 14, 31, tzinfo=UTC),
            filled_at=datetime(2026, 1, 14, 14, 31, 5, tzinfo=UTC),
            filled_avg_price=Decimal("450.25"),
            limit_price=None,
            stop_price=None,
        ),
    )
