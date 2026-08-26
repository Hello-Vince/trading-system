from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

BrokerUnavailableCode = Literal[
    "authentication_failed",
    "timeout",
    "rate_limited",
    "malformed_response",
    "provider_error",
]


class BrokerUnavailable(Exception):
    """Raised when a broker read fails in a way that must fail closed."""

    def __init__(self, code: BrokerUnavailableCode) -> None:
        self.code = code
        super().__init__(code)


class BrokerDisabled(Exception):
    """Raised when broker reads are attempted while trading is disabled."""


@dataclass(frozen=True, slots=True)
class BrokerAccount:
    status: str
    currency: str
    cash: Decimal
    equity: Decimal
    buying_power: Decimal
    trading_blocked: bool
    account_blocked: bool
    shorting_enabled: bool
    pattern_day_trader: bool | None
    multiplier: str


@dataclass(frozen=True, slots=True)
class MarketClock:
    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


@dataclass(frozen=True, slots=True)
class MarketSession:
    session_date: date
    open: datetime
    close: datetime


@dataclass(frozen=True, slots=True)
class BrokerAsset:
    symbol: str
    status: str
    tradable: bool
    fractionable: bool
    shortable: bool
    marginable: bool
    asset_class: str
    exchange: str


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    symbol: str
    side: str
    qty: Decimal
    avg_entry_price: Decimal | None
    current_price: Decimal | None
    market_value: Decimal | None
    unrealized_pl: Decimal | None


@dataclass(frozen=True, slots=True)
class BrokerOrder:
    id: str
    client_order_id: str | None
    symbol: str
    side: str
    qty: Decimal | None
    filled_qty: Decimal
    status: str
    order_type: str
    submitted_at: datetime | None
    filled_at: datetime | None
    filled_avg_price: Decimal | None
    limit_price: Decimal | None
    stop_price: Decimal | None


@dataclass(frozen=True, slots=True)
class BrokerStatusSnapshot:
    trading_mode: Literal["disabled", "paper"]
    availability: Literal["disabled", "available", "unavailable"]
    unavailable_code: BrokerUnavailableCode | None
    account: BrokerAccount | None
    clock: MarketClock | None
    calendar: tuple[MarketSession, ...]
    asset: BrokerAsset | None
    positions: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]


@dataclass(frozen=True, slots=True)
class PaperMarketOrderRequest:
    symbol: str
    qty: Decimal
    side: Literal["buy", "sell"]
    client_order_id: str


class BrokerGateway(Protocol):
    def get_account(self) -> BrokerAccount: ...

    def get_clock(self) -> MarketClock: ...

    def get_calendar(self, start: date, end: date) -> tuple[MarketSession, ...]: ...

    def get_asset(self, symbol: str) -> BrokerAsset: ...

    def list_positions(self) -> tuple[BrokerPosition, ...]: ...

    def list_orders(self) -> tuple[BrokerOrder, ...]: ...

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None: ...

    def submit_paper_market_order(
        self, request: PaperMarketOrderRequest
    ) -> BrokerOrder: ...

    def cancel_paper_order(self, broker_order_id: str) -> None: ...
