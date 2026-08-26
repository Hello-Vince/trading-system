from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from zoneinfo import ZoneInfo

import requests
from alpaca.common.exceptions import APIError
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import QueryOrderStatus
from alpaca.trading.models import Asset, Calendar, Clock, Order, Position, TradeAccount
from alpaca.trading.requests import GetCalendarRequest, GetOrdersRequest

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
)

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
    ) -> None:
        self._account = account or _default_account()
        self._clock = clock or _default_clock()
        self._calendar = calendar or _default_calendar(self._clock)
        self._asset = asset or _default_asset()
        self._positions = positions if positions is not None else _default_positions()
        self._orders = orders if orders is not None else _default_orders()
        self._failures = failures or {}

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
        return self._positions

    def list_orders(self) -> tuple[BrokerOrder, ...]:
        self._maybe_fail("list_orders")
        return self._orders

    def _maybe_fail(self, operation: str) -> None:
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

    def _execute[T](self, operation: Callable[..., T], *args: Any) -> T:
        try:
            return operation(*args)
        except BrokerUnavailable:
            raise
        except Exception as exc:
            raise BrokerUnavailable(_classify_request_error(exc)) from exc


def calendar_window(clock: MarketClock) -> tuple[date, date]:
    start = datetime.now(NEW_YORK).date()
    end = clock.next_close.astimezone(NEW_YORK).date()
    return start, end


def build_broker_gateway(settings: Settings) -> BrokerGateway:
    if settings.trading_mode == "disabled":
        return DisabledBrokerGateway()
    assert settings.alpaca_paper_api_key is not None
    assert settings.alpaca_paper_secret_key is not None
    return AlpacaPaperBroker(
        api_key=settings.alpaca_paper_api_key.get_secret_value(),
        secret_key=settings.alpaca_paper_secret_key.get_secret_value(),
    )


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
