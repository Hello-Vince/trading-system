from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal, cast
from zoneinfo import ZoneInfo

import polars as pl

from trading_system.domain.broker import MarketClock, MarketSession
from trading_system.domain.data import normalize_bars
from trading_system.domain.interfaces import MarketDataProvider, MarketDataRequest

NEW_YORK = ZoneInfo("America/New_York")
MAX_OPEN_WAIT = timedelta(minutes=30)

DeploymentAction = Literal["activate", "pause"]
DecisionTrigger = Literal["scheduled", "manual"]

NoTradeReason = Literal[
    "paused",
    "holiday",
    "market_closed",
    "stale_data",
    "missing_bars",
    "unresolved_order",
    "position_drift",
    "broker_unavailable",
    "release_not_approved",
    "trading_disabled",
    "spy_not_tradable",
    "account_blocked",
    "no_delta",
    "cancelled",
]

DEPLOYMENT_TRANSITIONS: dict[tuple[str, DeploymentAction], str] = {
    ("paused", "activate"): "active",
    ("active", "pause"): "paused",
}


@dataclass(frozen=True, slots=True)
class SessionResolution:
    execution_session: date | None
    last_completed_session: date | None
    no_trade_reason: NoTradeReason | None
    wait_until: datetime | None


@dataclass(frozen=True, slots=True)
class BarRefreshResult:
    bars: pl.DataFrame
    combined_content_sha256: str
    appended_sessions: tuple[date, ...]


def transition_deployment_state(current: str, action: DeploymentAction) -> str | None:
    next_state = DEPLOYMENT_TRANSITIONS.get((current, action))
    if next_state is None:
        if action == "activate" and current == "active":
            return None
        if action == "pause" and current == "paused":
            return None
        raise ValueError(f"invalid transition from {current} via {action}")
    return next_state


def _ny_date(value: datetime) -> date:
    return value.astimezone(NEW_YORK).date()


def _session_for_date(
    calendar: tuple[MarketSession, ...], session_date: date
) -> MarketSession | None:
    for session in calendar:
        if session.session_date == session_date:
            return session
    return None


def previous_trading_session(
    calendar: tuple[MarketSession, ...], session_date: date
) -> date | None:
    prior = tuple(
        sorted(
            session.session_date
            for session in calendar
            if session.session_date < session_date
        )
    )
    if not prior:
        return None
    return prior[-1]


def resolve_trading_session(
    *,
    clock: MarketClock,
    calendar: tuple[MarketSession, ...],
) -> SessionResolution:
    now = clock.timestamp.astimezone(NEW_YORK)
    execution_session = _ny_date(clock.timestamp)
    today_session = _session_for_date(calendar, execution_session)
    if today_session is None:
        return SessionResolution(
            execution_session=execution_session,
            last_completed_session=None,
            no_trade_reason="holiday",
            wait_until=None,
        )

    last_completed = previous_trading_session(calendar, execution_session)
    if last_completed is None:
        return SessionResolution(
            execution_session=execution_session,
            last_completed_session=None,
            no_trade_reason="missing_bars",
            wait_until=None,
        )

    if clock.is_open:
        return SessionResolution(
            execution_session=execution_session,
            last_completed_session=last_completed,
            no_trade_reason=None,
            wait_until=None,
        )

    next_open_ny = clock.next_open.astimezone(NEW_YORK)
    if _ny_date(clock.next_open) == execution_session and next_open_ny > now:
        wait_until = min(next_open_ny, now + MAX_OPEN_WAIT)
        return SessionResolution(
            execution_session=execution_session,
            last_completed_session=last_completed,
            no_trade_reason=None,
            wait_until=wait_until,
        )

    return SessionResolution(
        execution_session=execution_session,
        last_completed_session=last_completed,
        no_trade_reason="market_closed",
        wait_until=None,
    )


def append_daily_bars(
    release_bars: pl.DataFrame,
    *,
    provider: MarketDataProvider,
    symbol: str,
    release_end_date: date,
    last_completed_session: date,
    feed: str = "iex",
    adjustment: str = "all",
) -> BarRefreshResult:
    from trading_system.domain.data import bars_to_parquet, content_sha256

    normalized = normalize_bars(release_bars.filter(pl.col("symbol") == symbol.upper()))
    if normalized.is_empty():
        raise ValueError("release bars are empty")

    release_max_value = normalized.get_column("session_date").max()
    if release_max_value is None:
        raise ValueError("release bars are empty")
    release_max = cast(date, release_max_value)

    if release_max >= last_completed_session:
        combined = normalized
        digest = content_sha256(bars_to_parquet(combined))
        last_bar = combined.get_column("session_date").max()
        if last_bar != last_completed_session:
            raise ValueError("stale release bars for requested session")
        return BarRefreshResult(
            bars=combined,
            combined_content_sha256=digest,
            appended_sessions=(),
        )

    fetch_start = release_max + timedelta(days=1)
    _ = release_end_date
    fetched = provider.fetch_daily_bars(
        MarketDataRequest(
            symbols=(symbol.upper(),),
            start_date=fetch_start,
            end_date=last_completed_session,
            feed=feed,
            adjustment=adjustment,
        )
    )
    if fetched.is_empty():
        raise ValueError("missing appended bars")

    appended = normalize_bars(fetched.filter(pl.col("symbol") == symbol.upper()))
    combined = normalize_bars(pl.concat([normalized, appended], how="vertical_relaxed"))
    combined = combined.unique(subset=["symbol", "session_date"], keep="last").sort(
        "session_date"
    )
    last_bar = combined.get_column("session_date").max()
    if last_bar != last_completed_session:
        raise ValueError("stale or incomplete appended bars")

    digest = content_sha256(bars_to_parquet(combined))
    appended_sessions = tuple(
        sorted(
            {row["session_date"] for row in appended.select("session_date").to_dicts()}
        )
    )
    return BarRefreshResult(
        bars=combined,
        combined_content_sha256=digest,
        appended_sessions=appended_sessions,
    )


def paper_decision_workflow_id(deployment_id: str, execution_session: date) -> str:
    return f"paper-decision-{deployment_id}-{execution_session.isoformat()}"


def dispatch_workflow_id(execution_session: date) -> str:
    return f"paper-dispatch-{execution_session.isoformat()}"
