from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from alpaca.common.exceptions import APIError
from fastapi import FastAPI, HTTPException, status
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from trading_system.api.broker import router as broker_router
from trading_system.api.dependencies import broker_gateway, current_user, settings
from trading_system.application.broker import snapshot_broker_status
from trading_system.config import Settings, get_settings
from trading_system.domain.broker import (
    BrokerDisabled,
    BrokerGateway,
    BrokerUnavailable,
    PaperMarketOrderRequest,
)
from trading_system.infrastructure.broker import (
    BROKER_WRITE_METHODS,
    AlpacaPaperBroker,
    DisabledBrokerGateway,
    FakeBrokerGateway,
    _classify_request_error,
    _map_account,
    _map_asset,
    _map_clock,
    _map_order,
    _map_position,
    _map_session,
    build_broker_gateway,
)
from trading_system.infrastructure.models import User
from trading_system.infrastructure.timed_broker import TimedBrokerGateway


@pytest.fixture(autouse=True)
def clear_settings_cache() -> None:
    get_settings.cache_clear()


def api_error(message: str, status_code: int) -> APIError:
    http_error = SimpleNamespace(
        response=SimpleNamespace(status_code=status_code),
    )
    return APIError(json.dumps({"message": message}), http_error=http_error)


def test_settings_default_trading_mode_disabled() -> None:
    settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
    )
    assert settings.trading_mode == "disabled"
    assert settings.alpaca_paper_api_key is None
    assert settings.alpaca_paper_secret_key is None


def test_settings_rejects_paper_mode_without_credentials() -> None:
    with pytest.raises(ValidationError, match="ALPACA_PAPER_API_KEY"):
        Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            trading_mode="paper",
        )


def test_settings_rejects_live_mode() -> None:
    with pytest.raises(ValidationError):
        Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            trading_mode="live",  # type: ignore[arg-type]
        )


def test_settings_blank_paper_keys_treated_as_missing() -> None:
    with pytest.raises(ValidationError, match="ALPACA_PAPER_API_KEY"):
        Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            trading_mode="paper",
            alpaca_paper_api_key="",
            alpaca_paper_secret_key="paper-secret",
        )


def test_settings_paper_keys_do_not_read_market_data_keys() -> None:
    with pytest.raises(ValidationError, match="ALPACA_PAPER_API_KEY"):
        Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            trading_mode="paper",
            alpaca_api_key="market-data-key",
            alpaca_secret_key="market-data-secret",
        )


def test_build_broker_gateway_disabled_does_not_construct_trading_client() -> None:
    app_settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="disabled",
    )
    with patch("trading_system.infrastructure.broker.TradingClient") as trading_client:
        gateway = build_broker_gateway(app_settings)
        assert isinstance(gateway, TimedBrokerGateway)
        assert isinstance(gateway.inner, DisabledBrokerGateway)
        trading_client.assert_not_called()


def test_broker_adapters_do_not_expose_write_methods() -> None:
    for adapter in (
        AlpacaPaperBroker,
        DisabledBrokerGateway,
        FakeBrokerGateway,
        TimedBrokerGateway,
    ):
        public_methods = {
            name
            for name in dir(adapter)
            if not name.startswith("_") and callable(getattr(adapter, name))
        }
        assert public_methods.isdisjoint(BROKER_WRITE_METHODS)


def test_fake_broker_get_order_by_client_id() -> None:
    gateway = FakeBrokerGateway(orders=())
    request = PaperMarketOrderRequest(
        symbol="SPY",
        qty=Decimal("1"),
        side="buy",
        client_order_id="lookup-test",
    )
    assert gateway.get_order_by_client_id("lookup-test") is None
    gateway.submit_paper_market_order(request)
    found = gateway.get_order_by_client_id("lookup-test")
    assert found is not None
    assert found.client_order_id == "lookup-test"


def test_disabled_broker_write_methods_raise() -> None:
    gateway = DisabledBrokerGateway()
    request = PaperMarketOrderRequest(
        symbol="SPY",
        qty=Decimal("1"),
        side="buy",
        client_order_id="disabled",
    )
    with pytest.raises(BrokerDisabled):
        gateway.submit_paper_market_order(request)
    with pytest.raises(BrokerDisabled):
        gateway.get_order_by_client_id("disabled")


def test_fake_broker_returns_known_snapshot() -> None:
    gateway = FakeBrokerGateway()
    account = gateway.get_account()
    clock = gateway.get_clock()
    asset = gateway.get_asset("SPY")
    positions = gateway.list_positions()
    orders = gateway.list_orders()

    assert account.status == "ACTIVE"
    assert clock.is_open is True
    assert asset.symbol == "SPY"
    assert asset.tradable is True
    assert len(positions) == 1
    assert positions[0].symbol == "SPY"
    assert len(orders) == 1
    assert orders[0].symbol == "SPY"


def _invoke_fake_broker_failure(gateway: FakeBrokerGateway, failure: str) -> None:
    if failure == "get_calendar":
        gateway.get_calendar(date(2026, 1, 1), date(2026, 1, 31))
        return
    if failure == "get_asset":
        gateway.get_asset("SPY")
        return
    getattr(gateway, failure)()


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        ("get_account", "authentication_failed"),
        ("get_clock", "timeout"),
        ("get_calendar", "rate_limited"),
        ("get_asset", "malformed_response"),
        ("list_positions", "provider_error"),
        ("list_orders", "provider_error"),
    ],
)
def test_fake_broker_failures(failure: str, expected_code: str) -> None:
    gateway = FakeBrokerGateway(
        failures={failure: expected_code},  # type: ignore[arg-type]
    )
    with pytest.raises(BrokerUnavailable) as exc_info:
        _invoke_fake_broker_failure(gateway, failure)
    assert exc_info.value.code == expected_code


def test_adapter_maps_account() -> None:
    account = _map_account(
        SimpleNamespace(
            status=SimpleNamespace(value="ACTIVE"),
            currency="USD",
            cash="1000.50",
            equity="1000.50",
            buying_power="2000.00",
            trading_blocked=False,
            account_blocked=False,
            shorting_enabled=False,
            pattern_day_trader=None,
            multiplier="1",
        )
    )
    assert account.cash == Decimal("1000.50")
    assert account.pattern_day_trader is None


def test_adapter_maps_clock_session_asset_position_order() -> None:
    clock = _map_clock(
        SimpleNamespace(
            timestamp=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
            is_open=True,
            next_open=datetime(2026, 1, 16, 14, 30, tzinfo=UTC),
            next_close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
        )
    )
    session = _map_session(
        SimpleNamespace(
            date=date(2026, 1, 15),
            open=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
        )
    )
    asset = _map_asset(
        SimpleNamespace(
            symbol="SPY",
            status=SimpleNamespace(value="active"),
            tradable=True,
            fractionable=True,
            shortable=True,
            marginable=True,
            asset_class=SimpleNamespace(value="us_equity"),
            exchange="ARCA",
        )
    )
    position = _map_position(
        SimpleNamespace(
            symbol="SPY",
            side=SimpleNamespace(value="long"),
            qty="10",
            avg_entry_price="450.25",
            current_price="455.00",
            market_value="4550.00",
            unrealized_pl="47.50",
        )
    )
    order = _map_order(
        SimpleNamespace(
            id=uuid.uuid4(),
            client_order_id="client-1",
            symbol="SPY",
            side=SimpleNamespace(value="buy"),
            qty="10",
            filled_qty="10",
            status=SimpleNamespace(value="filled"),
            type=SimpleNamespace(value="market"),
            submitted_at=datetime(2026, 1, 14, 14, 31, tzinfo=UTC),
            filled_at=datetime(2026, 1, 14, 14, 31, 5, tzinfo=UTC),
            filled_avg_price="450.25",
            limit_price=None,
            stop_price=None,
        )
    )

    assert clock.is_open is True
    assert session.session_date == date(2026, 1, 15)
    assert asset.tradable is True
    assert position.qty == Decimal("10")
    assert order.order_type == "market"


def test_adapter_malformed_account_fails_closed() -> None:
    with pytest.raises(ValueError, match="invalid decimal value"):
        _map_account(
            SimpleNamespace(
                status=SimpleNamespace(value="ACTIVE"),
                currency="USD",
                cash="not-a-number",
                equity="1000.50",
                buying_power="2000.00",
                trading_blocked=False,
                account_blocked=False,
                shorting_enabled=False,
                pattern_day_trader=None,
                multiplier="1",
            )
        )


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (requests.Timeout("timed out"), "timeout"),
        (api_error("unauthorized", 401), "authentication_failed"),
        (api_error("forbidden", 403), "authentication_failed"),
        (api_error("slow down", 429), "rate_limited"),
        (api_error("server error", 500), "provider_error"),
        (requests.ConnectionError("connection reset"), "provider_error"),
        (ValueError("bad payload"), "malformed_response"),
    ],
)
def test_classify_request_error(exc: Exception, expected: str) -> None:
    assert _classify_request_error(exc) == expected


def test_alpaca_paper_broker_malformed_response_fails_closed() -> None:
    client = MagicMock()
    client.get_account.return_value = SimpleNamespace(
        status=SimpleNamespace(value="ACTIVE"),
        currency="USD",
        cash="not-a-number",
        equity="1000.50",
        buying_power="2000.00",
        trading_blocked=False,
        account_blocked=False,
        shorting_enabled=False,
        pattern_day_trader=None,
        multiplier="1",
    )
    broker = AlpacaPaperBroker(
        "paper-key", "paper-secret", client_factory=lambda *_: client
    )

    with pytest.raises(BrokerUnavailable) as exc_info:
        broker.get_account()

    assert exc_info.value.code == "malformed_response"


def test_alpaca_paper_broker_maps_errors_without_provider_text() -> None:
    client = MagicMock()
    client.get_account.side_effect = api_error("secret provider detail", 401)
    broker = AlpacaPaperBroker(
        "paper-key", "paper-secret", client_factory=lambda *_: client
    )

    with pytest.raises(BrokerUnavailable) as exc_info:
        broker.get_account()

    assert exc_info.value.code == "authentication_failed"
    assert "secret provider detail" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_snapshot_broker_status_disabled() -> None:
    app_settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="disabled",
    )
    snapshot = await snapshot_broker_status(app_settings, FakeBrokerGateway())
    assert snapshot.availability == "disabled"
    assert snapshot.account is None
    assert snapshot.orders == ()


@pytest.mark.asyncio
async def test_snapshot_broker_status_available() -> None:
    app_settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="paper",
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
    )
    snapshot = await snapshot_broker_status(app_settings, FakeBrokerGateway())
    assert snapshot.availability == "available"
    assert snapshot.account is not None
    assert snapshot.asset is not None
    assert snapshot.asset.tradable is True
    assert len(snapshot.positions) == 1
    assert len(snapshot.orders) == 1


@pytest.mark.asyncio
async def test_snapshot_broker_status_fail_closed() -> None:
    app_settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="paper",
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
    )
    gateway = FakeBrokerGateway(failures={"get_account": "timeout"})
    snapshot = await snapshot_broker_status(app_settings, gateway)
    assert snapshot.availability == "unavailable"
    assert snapshot.unavailable_code == "timeout"
    assert snapshot.account is None
    assert snapshot.positions == ()


def _broker_test_app(
    app_settings: Settings,
    gateway: BrokerGateway,
    user: User | None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(broker_router, prefix="/api/v1")

    async def override_settings() -> Settings:
        return app_settings

    async def override_gateway() -> BrokerGateway:
        return gateway

    app.dependency_overrides[settings] = override_settings
    app.dependency_overrides[broker_gateway] = override_gateway
    if user is not None:

        async def override_user() -> User:
            return user

        app.dependency_overrides[current_user] = override_user
    else:

        async def override_user_unauthenticated() -> User:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Bearer token is required",
            )

        app.dependency_overrides[current_user] = override_user_unauthenticated
    return app


@pytest.mark.asyncio
async def test_broker_status_route_requires_auth() -> None:
    app = _broker_test_app(
        Settings(jwt_secret="a-secure-test-secret-with-at-least-32-characters"),
        FakeBrokerGateway(),
        user=None,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/broker/status")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_broker_status_route_disabled_snapshot() -> None:
    owner = User(id=uuid.uuid4(), email="owner@example.com", password_hash="hash")
    app = _broker_test_app(
        Settings(jwt_secret="a-secure-test-secret-with-at-least-32-characters"),
        FakeBrokerGateway(),
        user=owner,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/broker/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["trading_mode"] == "disabled"
    assert payload["availability"] == "disabled"
    assert payload["account"] is None


@pytest.mark.asyncio
async def test_broker_status_route_available_snapshot() -> None:
    owner = User(id=uuid.uuid4(), email="owner@example.com", password_hash="hash")
    app_settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="paper",
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
    )
    app = _broker_test_app(app_settings, FakeBrokerGateway(), user=owner)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/broker/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["trading_mode"] == "paper"
    assert payload["availability"] == "available"
    assert payload["asset"]["symbol"] == "SPY"
    assert payload["asset"]["tradable"] is True
    assert payload["positions"][0]["symbol"] == "SPY"
    assert "secret" not in response.text.lower()


@pytest.mark.asyncio
async def test_broker_status_route_unavailable_snapshot() -> None:
    owner = User(id=uuid.uuid4(), email="owner@example.com", password_hash="hash")
    app_settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="paper",
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
    )
    gateway = FakeBrokerGateway(failures={"list_orders": "rate_limited"})
    app = _broker_test_app(app_settings, gateway, user=owner)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/v1/broker/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["availability"] == "unavailable"
    assert payload["unavailable_code"] == "rate_limited"
    assert payload["account"] is None
    assert payload["orders"] == []
