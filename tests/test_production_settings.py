from __future__ import annotations

import pytest
from pydantic import ValidationError

from trading_system.config import Settings, get_settings


@pytest.fixture(autouse=True)
def clear_settings_cache() -> None:
    get_settings.cache_clear()


def test_production_rejects_default_secrets() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(
            environment="production",
            jwt_secret="development-only-secret-change-me-now",
            bootstrap_token="production-bootstrap-token-value",
            s3_access_key="prod-access",
            s3_secret_key="prod-secret",
            s3_endpoint_url="https://s3.example.com",
            temporal_address="temporal.example.com:7233",
            temporal_tls=True,
        )


def test_production_rejects_minio_defaults() -> None:
    with pytest.raises(ValidationError, match="S3 credentials"):
        Settings(
            environment="production",
            jwt_secret="production-jwt-secret-with-at-least-32-chars",
            bootstrap_token="production-bootstrap-token-value",
            s3_access_key="minioadmin",
            s3_secret_key="minioadmin",
            s3_endpoint_url="https://s3.example.com",
            temporal_address="temporal.example.com:7233",
            temporal_tls=True,
        )


def test_production_requires_tls_for_remote_temporal() -> None:
    with pytest.raises(ValidationError, match="TEMPORAL_TLS"):
        Settings(
            environment="production",
            jwt_secret="production-jwt-secret-with-at-least-32-chars",
            bootstrap_token="production-bootstrap-token-value",
            s3_access_key="prod-access",
            s3_secret_key="prod-secret",
            s3_endpoint_url="https://s3.example.com",
            temporal_address="temporal.example.com:7233",
            temporal_tls=False,
        )


def test_production_loopback_allows_insecure_local_endpoints() -> None:
    settings = Settings(
        environment="production",
        jwt_secret="production-jwt-secret-with-at-least-32-chars",
        bootstrap_token="production-bootstrap-token-value",
        s3_access_key="prod-access",
        s3_secret_key="prod-secret",
        s3_endpoint_url="http://127.0.0.1:9000",
        temporal_address="localhost:7233",
        temporal_tls=False,
    )
    assert settings.environment == "production"


def test_rejects_live_credentials() -> None:
    with pytest.raises(ValidationError, match="live Alpaca"):
        Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            alpaca_live_api_key="live-key",
            alpaca_live_secret_key="live-secret",
        )


def test_paper_keys_must_differ_from_market_data_keys() -> None:
    with pytest.raises(ValidationError, match="paper API key"):
        Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            trading_mode="paper",
            alpaca_paper_api_key="shared-key",
            alpaca_paper_secret_key="paper-secret",
            alpaca_api_key="shared-key",
            alpaca_secret_key="market-secret",
        )


def test_development_allows_compose_defaults() -> None:
    settings = Settings(
        jwt_secret="development-only-secret-change-me-now",
        bootstrap_token="development-bootstrap-token",
        s3_access_key="minioadmin",
        s3_secret_key="minioadmin",
    )
    assert settings.environment == "development"
    assert "minioadmin" in settings.secret_values()
