from __future__ import annotations

import threading
from collections import deque

from trading_system.domain.observability import BrokerCallMetric

_MAX_SAMPLES = 1000


class ProcessBrokerMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: deque[BrokerCallMetric] = deque(maxlen=_MAX_SAMPLES)

    def record(
        self, operation: str, duration_ms: float, error_code: str | None
    ) -> None:
        sample = BrokerCallMetric(
            operation=operation,
            duration_ms=duration_ms,
            error_code=error_code,
        )
        with self._lock:
            self._calls.append(sample)

    def calls(self) -> tuple[BrokerCallMetric, ...]:
        with self._lock:
            return tuple(self._calls)

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()


_PROCESS_METRICS = ProcessBrokerMetrics()


def process_broker_metrics() -> ProcessBrokerMetrics:
    return _PROCESS_METRICS
