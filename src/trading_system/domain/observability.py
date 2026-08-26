from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlparse

AlertKind = Literal[
    "stale_data",
    "broker_outage",
    "failed_reconciliation",
    "position_drift",
    "kill_switch_engaged",
]
AlertSeverity = Literal["warning", "critical"]
ComponentStatus = Literal[
    "ok",
    "unavailable",
    "disabled",
    "unconfigured",
    "degraded",
]
ReadinessStatus = Literal["ready", "degraded", "not_ready"]
BrokerErrorCode = Literal[
    "authentication_failed",
    "timeout",
    "rate_limited",
    "malformed_response",
    "provider_error",
    "disabled",
]

CORRELATION_KEYS = frozenset(
    {
        "request_id",
        "owner_id",
        "job_id",
        "workflow_id",
        "deployment_id",
        "decision_id",
        "intent_id",
        "client_order_id",
        "broker_order_id",
        "evaluation_id",
        "as_of_session",
        "reconciliation_status",
        "trigger",
        "resource_id",
    }
)

SECRET_KEY_FRAGMENTS = (
    "secret",
    "password",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "access_key",
    "dsn",
    "webhook",
    "credential",
)

NO_TRADE_ALERT_KINDS: dict[str, AlertKind] = {
    "stale_data": "stale_data",
    "missing_bars": "stale_data",
    "broker_unavailable": "broker_outage",
    "unresolved_order": "failed_reconciliation",
    "position_drift": "position_drift",
}

DEFAULT_INSECURE_JWT_SECRET = "development-only-secret-change-me-now"
DEFAULT_INSECURE_BOOTSTRAP_TOKEN = "development-bootstrap-token"
DEFAULT_INSECURE_S3_KEY = "minioadmin"
REDACTED = "[redacted]"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
DISPOSABLE_COMPOSE_PREFIX = "trading-system-dr-"

ALERT_KINDS: tuple[AlertKind, ...] = (
    "stale_data",
    "broker_outage",
    "failed_reconciliation",
    "position_drift",
    "kill_switch_engaged",
)


@dataclass(frozen=True, slots=True)
class OperationalAlert:
    kind: AlertKind
    severity: AlertSeverity
    fingerprint: str
    detail: Mapping[str, object]
    deployment_id: str | None = None
    as_of_session: date | None = None


class AlertSink(Protocol):
    def emit(self, alert: OperationalAlert) -> None: ...


@dataclass(frozen=True, slots=True)
class DecisionMetricRow:
    outcome: str
    no_trade_reason: str | None


@dataclass(frozen=True, slots=True)
class OrderMetricRow:
    status: str
    side: str
    sizing_price: Decimal
    filled_avg_price: Decimal | None


@dataclass(frozen=True, slots=True)
class DeploymentMetricRow:
    reconciliation_status: str
    last_reconciled_at: datetime | None


@dataclass(frozen=True, slots=True)
class BrokerCallMetric:
    operation: str
    duration_ms: float
    error_code: str | None


@dataclass(frozen=True, slots=True)
class OperationalMetricsSnapshot:
    outcome_counts: dict[str, int]
    no_trade_reason_counts: dict[str, int]
    stale_data_count: int
    submission_count: int
    fill_count: int
    partial_fill_count: int
    reject_count: int
    realized_slippage_bps: tuple[float, ...]
    drift_count: int
    unresolved_order_count: int
    reconciliation_age_seconds: tuple[float, ...]
    broker_latency_ms: dict[str, tuple[float, ...]]
    broker_error_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class ProductionSettingsInput:
    jwt_secret: str
    bootstrap_token: str
    s3_access_key: str
    s3_secret_key: str
    s3_endpoint_url: str | None
    temporal_address: str
    temporal_tls: bool
    trading_mode: str
    paper_api_key: str | None
    paper_secret_key: str | None
    market_data_api_key: str | None
    market_data_secret_key: str | None
    live_api_key: str | None
    live_secret_key: str | None


def key_looks_secret(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return any(fragment in lowered for fragment in SECRET_KEY_FRAGMENTS)


def redact_value(key: str, value: object, *, secrets: Sequence[str] = ()) -> object:
    if key_looks_secret(key):
        return REDACTED
    if callable(getattr(value, "get_secret_value", None)):
        return REDACTED
    if isinstance(value, Mapping):
        return redact_mapping(value, secrets=secrets)
    if isinstance(value, list):
        return [redact_value(key, item, secrets=secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(key, item, secrets=secrets) for item in value)
    if isinstance(value, str):
        return sanitize_error_message(value, tuple(secrets), max_length=len(value))
    return value


def redact_mapping(
    mapping: Mapping[str, object], *, secrets: Sequence[str] = ()
) -> dict[str, object]:
    return {
        str(key): redact_value(str(key), value, secrets=secrets)
        for key, value in mapping.items()
    }


def sanitize_error_message(
    message: str, secrets: Sequence[str], *, max_length: int = 1000
) -> str:
    redacted = message
    for secret in secrets:
        if secret and len(secret) >= 8 and secret in redacted:
            redacted = redacted.replace(secret, REDACTED)
    return redacted[:max_length]


def alert_severity(kind: AlertKind) -> AlertSeverity:
    if kind in {"broker_outage", "failed_reconciliation", "kill_switch_engaged"}:
        return "critical"
    return "warning"


def alert_fingerprint(
    *,
    kind: AlertKind,
    deployment_id: str | None,
    as_of_session: date | None,
    extra: str = "",
) -> str:
    payload = (
        f"{kind}|{deployment_id or ''}|{as_of_session.isoformat() if as_of_session else ''}|"
        f"{extra}"
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def realized_slippage_bps(
    *,
    side: str,
    sizing_price: Decimal,
    filled_avg_price: Decimal,
) -> Decimal | None:
    if sizing_price <= 0:
        return None
    if side == "buy":
        delta = filled_avg_price - sizing_price
    else:
        delta = sizing_price - filled_avg_price
    return (delta / sizing_price) * Decimal("10000")


def reconciliation_age_seconds(
    last_reconciled_at: datetime | None, *, now: datetime
) -> float | None:
    if last_reconciled_at is None:
        return None
    return max(0.0, (now - last_reconciled_at).total_seconds())


def _count(values: Sequence[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return counts


def aggregate_operational_metrics(
    *,
    decisions: Sequence[DecisionMetricRow],
    orders: Sequence[OrderMetricRow],
    deployments: Sequence[DeploymentMetricRow],
    broker_calls: Sequence[BrokerCallMetric],
    now: datetime,
) -> OperationalMetricsSnapshot:
    outcome_counts = _count([row.outcome for row in decisions])
    reason_counts = _count(
        [row.no_trade_reason for row in decisions if row.no_trade_reason is not None]
    )
    slippage: list[float] = []
    for order in orders:
        if order.filled_avg_price is None:
            continue
        value = realized_slippage_bps(
            side=order.side,
            sizing_price=order.sizing_price,
            filled_avg_price=order.filled_avg_price,
        )
        if value is not None:
            slippage.append(float(value))
    ages: list[float] = []
    for deployment in deployments:
        age = reconciliation_age_seconds(deployment.last_reconciled_at, now=now)
        if age is not None:
            ages.append(age)
    latency: dict[str, list[float]] = {}
    errors: dict[str, int] = {}
    for call in broker_calls:
        latency.setdefault(call.operation, []).append(call.duration_ms)
        if call.error_code is not None:
            errors[call.error_code] = errors.get(call.error_code, 0) + 1
    return OperationalMetricsSnapshot(
        outcome_counts=outcome_counts,
        no_trade_reason_counts=reason_counts,
        stale_data_count=reason_counts.get("stale_data", 0)
        + reason_counts.get("missing_bars", 0),
        submission_count=outcome_counts.get("submitted", 0),
        fill_count=sum(1 for order in orders if order.status == "filled"),
        partial_fill_count=sum(
            1 for order in orders if order.status == "partially_filled"
        ),
        reject_count=sum(1 for order in orders if order.status == "rejected"),
        realized_slippage_bps=tuple(slippage),
        drift_count=sum(
            1 for row in deployments if row.reconciliation_status == "position_drift"
        ),
        unresolved_order_count=sum(
            1 for row in deployments if row.reconciliation_status == "unresolved_order"
        ),
        reconciliation_age_seconds=tuple(ages),
        broker_latency_ms={key: tuple(values) for key, values in latency.items()},
        broker_error_counts=errors,
    )


def snapshot_as_json(snapshot: OperationalMetricsSnapshot) -> dict[str, Any]:
    encoded = json.dumps(
        {
            "outcome_counts": snapshot.outcome_counts,
            "no_trade_reason_counts": snapshot.no_trade_reason_counts,
            "stale_data_count": snapshot.stale_data_count,
            "submission_count": snapshot.submission_count,
            "fill_count": snapshot.fill_count,
            "partial_fill_count": snapshot.partial_fill_count,
            "reject_count": snapshot.reject_count,
            "realized_slippage_bps": list(snapshot.realized_slippage_bps),
            "drift_count": snapshot.drift_count,
            "unresolved_order_count": snapshot.unresolved_order_count,
            "reconciliation_age_seconds": list(snapshot.reconciliation_age_seconds),
            "broker_latency_ms": {
                key: list(values) for key, values in snapshot.broker_latency_ms.items()
            },
            "broker_error_counts": snapshot.broker_error_counts,
        },
        sort_keys=True,
    )
    return cast(dict[str, Any], json.loads(encoded))


def overall_readiness(
    *,
    postgres: ComponentStatus,
    temporal: ComponentStatus,
    artifacts: ComponentStatus,
    broker: ComponentStatus,
    market_data: ComponentStatus,
) -> ReadinessStatus:
    required = (postgres, temporal, artifacts)
    if any(status == "unavailable" for status in required):
        return "not_ready"
    if (
        temporal == "degraded"
        or broker == "unavailable"
        or market_data == "unavailable"
    ):
        return "degraded"
    return "ready"


def hostname_from_address(address: str) -> str:
    value = address.strip()
    parsed = urlparse(value if "://" in value else f"//{value}")
    if parsed.hostname:
        return parsed.hostname
    return value.split("/")[0].split("@")[-1]


def is_loopback_host(host: str) -> bool:
    return host.lower().strip() in LOOPBACK_HOSTS


def is_disposable_compose_project(name: str) -> bool:
    return name.startswith(DISPOSABLE_COMPOSE_PREFIX) and len(name) > len(
        DISPOSABLE_COMPOSE_PREFIX
    )


def validate_credential_separation(
    *,
    trading_mode: str,
    paper_api_key: str | None,
    paper_secret_key: str | None,
    market_data_api_key: str | None,
    market_data_secret_key: str | None,
    live_api_key: str | None,
    live_secret_key: str | None,
) -> None:
    errors: list[str] = []
    if live_api_key or live_secret_key:
        errors.append("live Alpaca credentials are not supported")
    if trading_mode == "paper":
        if (
            paper_api_key
            and market_data_api_key
            and paper_api_key == market_data_api_key
        ):
            errors.append("paper API key must differ from market-data API key")
        if (
            paper_secret_key
            and market_data_secret_key
            and paper_secret_key == market_data_secret_key
        ):
            errors.append("paper secret key must differ from market-data secret key")
    if errors:
        raise ValueError("; ".join(errors))


def validate_production_settings(settings: ProductionSettingsInput) -> None:
    errors: list[str] = []
    if settings.jwt_secret == DEFAULT_INSECURE_JWT_SECRET:
        errors.append("JWT_SECRET must not use the development default")
    if settings.bootstrap_token == DEFAULT_INSECURE_BOOTSTRAP_TOKEN:
        errors.append("BOOTSTRAP_TOKEN must not use the development default")
    if (
        settings.s3_access_key == DEFAULT_INSECURE_S3_KEY
        or settings.s3_secret_key == DEFAULT_INSECURE_S3_KEY
    ):
        errors.append("S3 credentials must not use the MinIO development default")
    if settings.trading_mode not in {"disabled", "paper"}:
        errors.append("TRADING_MODE must be disabled or paper")
    try:
        validate_credential_separation(
            trading_mode=settings.trading_mode,
            paper_api_key=settings.paper_api_key,
            paper_secret_key=settings.paper_secret_key,
            market_data_api_key=settings.market_data_api_key,
            market_data_secret_key=settings.market_data_secret_key,
            live_api_key=settings.live_api_key,
            live_secret_key=settings.live_secret_key,
        )
    except ValueError as exc:
        errors.append(str(exc))
    temporal_host = hostname_from_address(settings.temporal_address)
    if not is_loopback_host(temporal_host) and not settings.temporal_tls:
        errors.append("TEMPORAL_TLS must be enabled for non-loopback Temporal hosts")
    if settings.s3_endpoint_url:
        parsed = urlparse(settings.s3_endpoint_url)
        host = parsed.hostname or hostname_from_address(settings.s3_endpoint_url)
        if not is_loopback_host(host) and parsed.scheme != "https":
            errors.append("S3_ENDPOINT_URL must use HTTPS for non-loopback hosts")
    if errors:
        raise ValueError("; ".join(errors))
