from __future__ import annotations

from fastapi import APIRouter

from trading_system.api.dependencies import BrokerDep, CurrentUser, SettingsDep
from trading_system.api.schemas import (
    BrokerAccountResponse,
    BrokerAssetResponse,
    BrokerOrderResponse,
    BrokerPositionResponse,
    BrokerStatusResponse,
    MarketClockResponse,
    MarketSessionResponse,
)
from trading_system.application.broker import snapshot_broker_status
from trading_system.domain.broker import BrokerStatusSnapshot

router = APIRouter(prefix="/broker", tags=["broker"])


def broker_status_response(snapshot: BrokerStatusSnapshot) -> BrokerStatusResponse:
    return BrokerStatusResponse(
        trading_mode=snapshot.trading_mode,
        availability=snapshot.availability,
        unavailable_code=snapshot.unavailable_code,
        account=(
            BrokerAccountResponse(
                status=snapshot.account.status,
                currency=snapshot.account.currency,
                cash=snapshot.account.cash,
                equity=snapshot.account.equity,
                buying_power=snapshot.account.buying_power,
                trading_blocked=snapshot.account.trading_blocked,
                account_blocked=snapshot.account.account_blocked,
                shorting_enabled=snapshot.account.shorting_enabled,
                pattern_day_trader=snapshot.account.pattern_day_trader,
                multiplier=snapshot.account.multiplier,
            )
            if snapshot.account is not None
            else None
        ),
        clock=(
            MarketClockResponse(
                timestamp=snapshot.clock.timestamp,
                is_open=snapshot.clock.is_open,
                next_open=snapshot.clock.next_open,
                next_close=snapshot.clock.next_close,
            )
            if snapshot.clock is not None
            else None
        ),
        calendar=[
            MarketSessionResponse(
                session_date=session.session_date,
                open=session.open,
                close=session.close,
            )
            for session in snapshot.calendar
        ],
        asset=(
            BrokerAssetResponse(
                symbol=snapshot.asset.symbol,
                status=snapshot.asset.status,
                tradable=snapshot.asset.tradable,
                fractionable=snapshot.asset.fractionable,
                shortable=snapshot.asset.shortable,
                marginable=snapshot.asset.marginable,
                asset_class=snapshot.asset.asset_class,
                exchange=snapshot.asset.exchange,
            )
            if snapshot.asset is not None
            else None
        ),
        positions=[
            BrokerPositionResponse(
                symbol=position.symbol,
                side=position.side,
                qty=position.qty,
                avg_entry_price=position.avg_entry_price,
                current_price=position.current_price,
                market_value=position.market_value,
                unrealized_pl=position.unrealized_pl,
            )
            for position in snapshot.positions
        ],
        orders=[
            BrokerOrderResponse(
                id=order.id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                qty=order.qty,
                filled_qty=order.filled_qty,
                status=order.status,
                order_type=order.order_type,
                submitted_at=order.submitted_at,
                filled_at=order.filled_at,
                filled_avg_price=order.filled_avg_price,
                limit_price=order.limit_price,
                stop_price=order.stop_price,
            )
            for order in snapshot.orders
        ],
    )


@router.get("/status", response_model=BrokerStatusResponse)
async def broker_status(
    _user: CurrentUser,
    settings: SettingsDep,
    gateway: BrokerDep,
) -> BrokerStatusResponse:
    snapshot = await snapshot_broker_status(settings, gateway)
    return broker_status_response(snapshot)
