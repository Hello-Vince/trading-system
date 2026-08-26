from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import structlog
from pydantic import SecretStr

from trading_system.domain.observability import (
    BrokerCallMetric,
    DecisionMetricRow,
    DeploymentMetricRow,
    OrderMetricRow,
    ProductionSettingsInput,
    aggregate_operational_metrics,
    alert_fingerprint,
    hostname_from_address,
    is_disposable_compose_project,
    is_loopback_host,
    key_looks_secret,
    overall_readiness,
    realized_slippage_bps,
    reconciliation_age_seconds,
    redact_mapping,
    sanitize_error_message,
    snapshot_as_json,
    validate_credential_separation,
    validate_production_settings,
)
from trading_system.logging import configure_logging


def _production_input(**overrides: object) -> ProductionSettingsInput:
    payload = {
        "jwt_secret": "production-jwt-secret-with-at-least-32-chars",
        "bootstrap_token": "production-bootstrap-token-value",
        "s3_access_key": "prod-access",
        "s3_secret_key": "prod-secret",
        "s3_endpoint_url": "https://s3.example.com",
        "temporal_address": "temporal.example.com:7233",
        "temporal_tls": True,
        "trading_mode": "paper",
        "paper_api_key": "paper-key-value",
        "paper_secret_key": "paper-secret-value",
        "market_data_api_key": "md-key-value",
        "market_data_secret_key": "md-secret-value",
        "live_api_key": None,
        "live_secret_key": None,
    }
    payload.update(overrides)
    return ProductionSettingsInput(**payload)  # type: ignore[arg-type]


def test_redaction_and_error_sanitization() -> None:
    mapping = redact_mapping(
        {
            "jwt_secret": "super-secret-value",
            "request_id": "abc",
            "nested": {"api_key": "hidden-key", "path": "/ready"},
            "message": "boom super-secret-value leaked",
        },
        secrets=("super-secret-value",),
    )
    assert mapping["jwt_secret"] == "[redacted]"
    assert mapping["request_id"] == "abc"
    nested = mapping["nested"]
    assert isinstance(nested, dict)
    assert nested["api_key"] == "[redacted]"
    assert nested["path"] == "/ready"
    assert mapping["message"] == "boom [redacted] leaked"
    assert key_looks_secret("ALERT_WEBHOOK_URL")
    assert (
        sanitize_error_message("token=abcdefghijk", ("abcdefghijk",))
        == "token=[redacted]"
    )
    assert redact_mapping({"note": SecretStr("hidden-secret-value")})["note"] == (
        "[redacted]"
    )


def test_slippage_and_reconciliation_age() -> None:
    buy = realized_slippage_bps(
        side="buy",
        sizing_price=Decimal("100"),
        filled_avg_price=Decimal("101"),
    )
    sell = realized_slippage_bps(
        side="sell",
        sizing_price=Decimal("100"),
        filled_avg_price=Decimal("99"),
    )
    assert buy == Decimal("100")
    assert sell == Decimal("100")
    assert (
        realized_slippage_bps(
            side="buy",
            sizing_price=Decimal("0"),
            filled_avg_price=Decimal("1"),
        )
        is None
    )
    now = datetime(2026, 1, 15, 16, 0, tzinfo=UTC)
    age = reconciliation_age_seconds(datetime(2026, 1, 15, 15, 0, tzinfo=UTC), now=now)
    assert age == 3600.0
    assert reconciliation_age_seconds(None, now=now) is None


def test_metrics_aggregation() -> None:
    now = datetime(2026, 1, 15, 16, 0, tzinfo=UTC)
    snapshot = aggregate_operational_metrics(
        decisions=[
            DecisionMetricRow(outcome="submitted", no_trade_reason=None),
            DecisionMetricRow(outcome="no_trade", no_trade_reason="stale_data"),
            DecisionMetricRow(outcome="no_trade", no_trade_reason="missing_bars"),
        ],
        orders=[
            OrderMetricRow(
                status="filled",
                side="buy",
                sizing_price=Decimal("100"),
                filled_avg_price=Decimal("100.5"),
            ),
            OrderMetricRow(
                status="rejected",
                side="sell",
                sizing_price=Decimal("100"),
                filled_avg_price=None,
            ),
        ],
        deployments=[
            DeploymentMetricRow(
                reconciliation_status="position_drift",
                last_reconciled_at=now - timedelta(minutes=5),
            ),
            DeploymentMetricRow(
                reconciliation_status="unresolved_order",
                last_reconciled_at=None,
            ),
        ],
        broker_calls=[
            BrokerCallMetric("get_clock", 12.0, None),
            BrokerCallMetric("get_account", 30.0, "timeout"),
        ],
        now=now,
    )
    assert snapshot.submission_count == 1
    assert snapshot.stale_data_count == 2
    assert snapshot.fill_count == 1
    assert snapshot.reject_count == 1
    assert snapshot.drift_count == 1
    assert snapshot.unresolved_order_count == 1
    assert snapshot.broker_error_counts["timeout"] == 1
    encoded = snapshot_as_json(snapshot)
    assert encoded["stale_data_count"] == 2
    assert "secret" not in json.dumps(encoded)


def test_readiness_and_hosts() -> None:
    assert (
        overall_readiness(
            postgres="ok",
            temporal="ok",
            artifacts="ok",
            broker="disabled",
            market_data="unconfigured",
        )
        == "ready"
    )
    assert (
        overall_readiness(
            postgres="ok",
            temporal="ok",
            artifacts="ok",
            broker="unavailable",
            market_data="ok",
        )
        == "degraded"
    )
    assert (
        overall_readiness(
            postgres="ok",
            temporal="degraded",
            artifacts="ok",
            broker="ok",
            market_data="ok",
        )
        == "degraded"
    )
    assert (
        overall_readiness(
            postgres="unavailable",
            temporal="ok",
            artifacts="ok",
            broker="ok",
            market_data="ok",
        )
        == "not_ready"
    )
    assert hostname_from_address("localhost:7233") == "localhost"
    assert hostname_from_address("http://minio:9000") == "minio"
    assert is_loopback_host("127.0.0.1")
    assert not is_loopback_host("temporal")
    assert is_disposable_compose_project("trading-system-dr-123")
    assert not is_disposable_compose_project("trading-system")
    assert not is_disposable_compose_project("trading-system-dr-")


def test_production_settings_rules() -> None:
    validate_production_settings(_production_input())
    with pytest.raises(ValueError, match="JWT_SECRET"):
        validate_production_settings(
            _production_input(jwt_secret="development-only-secret-change-me-now")
        )
    with pytest.raises(ValueError, match="TEMPORAL_TLS"):
        validate_production_settings(_production_input(temporal_tls=False))
    with pytest.raises(ValueError, match="HTTPS"):
        validate_production_settings(
            _production_input(s3_endpoint_url="http://minio.example.com:9000")
        )
    with pytest.raises(ValueError, match="paper API key"):
        validate_credential_separation(
            trading_mode="paper",
            paper_api_key="same",
            paper_secret_key="paper-secret-value",
            market_data_api_key="same",
            market_data_secret_key="md-secret-value",
            live_api_key=None,
            live_secret_key=None,
        )
    with pytest.raises(ValueError, match="live Alpaca"):
        validate_credential_separation(
            trading_mode="disabled",
            paper_api_key=None,
            paper_secret_key=None,
            market_data_api_key=None,
            market_data_secret_key=None,
            live_api_key="live-key",
            live_secret_key="live-secret",
        )
    fingerprint = alert_fingerprint(
        kind="stale_data",
        deployment_id="dep",
        as_of_session=date(2026, 1, 15),
    )
    assert len(fingerprint) == 64


def test_restore_script_refuses_default_compose_project() -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["bash", str(root / "scripts" / "restore-local-verify.sh")],
        cwd=root,
        env={**os.environ, "COMPOSE_PROJECT_NAME": "trading-system"},
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "non-disposable" in result.stderr


def test_structlog_redacts_secret_keys(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", secrets=("leaked-secret-value",))
    structlog.get_logger("trading_system.redaction_test").info(
        "event",
        jwt_secret="leaked-secret-value",
        note="leaked-secret-value in message",
    )
    captured = capsys.readouterr()
    assert "leaked-secret-value" not in captured.out
    assert "[redacted]" in captured.out
