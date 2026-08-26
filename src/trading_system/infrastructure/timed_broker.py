from __future__ import annotations

from collections.abc import Callable
from datetime import date
from time import perf_counter

from trading_system.domain.broker import (
    BrokerAccount,
    BrokerAsset,
    BrokerDisabled,
    BrokerGateway,
    BrokerOrder,
    BrokerPosition,
    BrokerUnavailable,
    MarketClock,
    MarketSession,
    PaperMarketOrderRequest,
)
from trading_system.infrastructure.metrics import (
    ProcessBrokerMetrics,
    process_broker_metrics,
)


class TimedBrokerGateway:
    def __init__(
        self,
        inner: BrokerGateway,
        recorder: ProcessBrokerMetrics | None = None,
    ) -> None:
        self._inner = inner
        self._recorder = recorder or process_broker_metrics()

    @property
    def inner(self) -> BrokerGateway:
        return self._inner

    def _timed[T](self, operation: str, call: Callable[..., T], *args: object) -> T:
        started = perf_counter()
        error_code: str | None = None
        try:
            return call(*args)
        except BrokerUnavailable as exc:
            error_code = exc.code
            raise
        except BrokerDisabled:
            error_code = "disabled"
            raise
        finally:
            duration_ms = round((perf_counter() - started) * 1000, 2)
            self._recorder.record(operation, duration_ms, error_code)

    def get_account(self) -> BrokerAccount:
        return self._timed("get_account", self._inner.get_account)

    def get_clock(self) -> MarketClock:
        return self._timed("get_clock", self._inner.get_clock)

    def get_calendar(self, start: date, end: date) -> tuple[MarketSession, ...]:
        return self._timed("get_calendar", self._inner.get_calendar, start, end)

    def get_asset(self, symbol: str) -> BrokerAsset:
        return self._timed("get_asset", self._inner.get_asset, symbol)

    def list_positions(self) -> tuple[BrokerPosition, ...]:
        return self._timed("list_positions", self._inner.list_positions)

    def list_orders(self) -> tuple[BrokerOrder, ...]:
        return self._timed("list_orders", self._inner.list_orders)

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        return self._timed(
            "get_order_by_client_id",
            self._inner.get_order_by_client_id,
            client_order_id,
        )

    def submit_paper_market_order(
        self, request: PaperMarketOrderRequest
    ) -> BrokerOrder:
        return self._timed(
            "submit_paper_market_order",
            self._inner.submit_paper_market_order,
            request,
        )

    def cancel_paper_order(self, broker_order_id: str) -> None:
        self._timed(
            "cancel_paper_order", self._inner.cancel_paper_order, broker_order_id
        )
