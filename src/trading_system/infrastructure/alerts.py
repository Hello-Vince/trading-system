from __future__ import annotations

import json
from collections.abc import Sequence
from urllib.error import URLError
from urllib.request import Request, urlopen

import structlog

from trading_system.domain.observability import AlertSink, OperationalAlert

logger = structlog.get_logger(__name__)


class LogAlertSink:
    def emit(self, alert: OperationalAlert) -> None:
        logger.warning(
            "operational.alert",
            kind=alert.kind,
            severity=alert.severity,
            fingerprint=alert.fingerprint,
            deployment_id=alert.deployment_id,
            as_of_session=(
                alert.as_of_session.isoformat()
                if alert.as_of_session is not None
                else None
            ),
        )


class RecordingAlertSink:
    def __init__(self) -> None:
        self.alerts: list[OperationalAlert] = []

    def emit(self, alert: OperationalAlert) -> None:
        self.alerts.append(alert)


class FailingAlertSink:
    def emit(self, alert: OperationalAlert) -> None:
        raise RuntimeError("alert sink failed")


class WebhookAlertSink:
    def __init__(self, url: str, *, timeout_seconds: float = 2.0) -> None:
        self._url = url
        self._timeout_seconds = timeout_seconds

    def emit(self, alert: OperationalAlert) -> None:
        payload = json.dumps(
            {
                "kind": alert.kind,
                "severity": alert.severity,
                "fingerprint": alert.fingerprint,
                "deployment_id": alert.deployment_id,
                "as_of_session": (
                    alert.as_of_session.isoformat()
                    if alert.as_of_session is not None
                    else None
                ),
                "detail": dict(alert.detail),
            },
            sort_keys=True,
        ).encode()
        request = Request(
            self._url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self._timeout_seconds) as response:
                response.read(64)
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise RuntimeError("webhook delivery failed") from exc


class CompositeAlertSink:
    def __init__(self, sinks: Sequence[AlertSink]) -> None:
        self._sinks = tuple(sinks)

    def emit(self, alert: OperationalAlert) -> None:
        for sink in self._sinks:
            sink.emit(alert)
