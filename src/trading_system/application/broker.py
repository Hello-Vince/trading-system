from __future__ import annotations

import asyncio

from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerGateway,
    BrokerStatusSnapshot,
    BrokerUnavailable,
)
from trading_system.infrastructure.broker import STATUS_ASSET_SYMBOL, calendar_window


async def snapshot_broker_status(
    settings: Settings,
    gateway: BrokerGateway,
) -> BrokerStatusSnapshot:
    if settings.trading_mode == "disabled":
        return BrokerStatusSnapshot(
            trading_mode="disabled",
            availability="disabled",
            unavailable_code=None,
            account=None,
            clock=None,
            calendar=(),
            asset=None,
            positions=(),
            orders=(),
        )

    try:
        account = await asyncio.to_thread(gateway.get_account)
        clock = await asyncio.to_thread(gateway.get_clock)
        start, end = calendar_window(clock)
        calendar = await asyncio.to_thread(gateway.get_calendar, start, end)
        asset = await asyncio.to_thread(gateway.get_asset, STATUS_ASSET_SYMBOL)
        positions = await asyncio.to_thread(gateway.list_positions)
        orders = await asyncio.to_thread(gateway.list_orders)
    except BrokerUnavailable as exc:
        return BrokerStatusSnapshot(
            trading_mode="paper",
            availability="unavailable",
            unavailable_code=exc.code,
            account=None,
            clock=None,
            calendar=(),
            asset=None,
            positions=(),
            orders=(),
        )

    return BrokerStatusSnapshot(
        trading_mode="paper",
        availability="available",
        unavailable_code=None,
        account=account,
        clock=clock,
        calendar=calendar,
        asset=asset,
        positions=positions,
        orders=orders,
    )
