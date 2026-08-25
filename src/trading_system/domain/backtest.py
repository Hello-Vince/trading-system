from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import polars as pl

from trading_system.domain.data import normalize_bars
from trading_system.domain.interfaces import ExecutionModel, Strategy


@dataclass(frozen=True, slots=True)
class ProportionalExecutionModel:
    commission_bps: float = 0.0
    slippage_bps: float = 5.0

    def __post_init__(self) -> None:
        if self.commission_bps < 0 or self.slippage_bps < 0:
            raise ValueError("execution costs cannot be negative")

    def buy_price(self, market_open: float) -> float:
        return market_open * (1 + self.slippage_bps / 10_000)

    def sell_price(self, market_open: float) -> float:
        return market_open * (1 - self.slippage_bps / 10_000)

    def commission(self, notional: float) -> float:
        return abs(notional) * self.commission_bps / 10_000


@dataclass(frozen=True, slots=True)
class BacktestResult:
    summary: dict[str, Any]
    equity_curve: pl.DataFrame
    positions: pl.DataFrame
    trades: pl.DataFrame


def compute_metrics(
    equities: list[float],
    *,
    initial_cash: float,
    trade_notionals: list[float],
    exposures: list[float],
) -> dict[str, float | int]:
    return _metrics(
        equities,
        initial_cash=initial_cash,
        trade_notionals=trade_notionals,
        exposures=exposures,
    )


def _metrics(
    equities: list[float],
    *,
    initial_cash: float,
    trade_notionals: list[float],
    exposures: list[float],
) -> dict[str, float | int]:
    values = np.asarray(equities, dtype=np.float64)
    returns = values[1:] / values[:-1] - 1 if len(values) > 1 else np.array([])
    total_return = values[-1] / initial_cash - 1
    periods = max(len(returns), 1)
    cagr = (values[-1] / initial_cash) ** (252 / periods) - 1
    volatility = (
        float(np.std(returns, ddof=1) * math.sqrt(252)) if len(returns) > 1 else 0.0
    )
    sharpe = (
        float(np.mean(returns) / np.std(returns, ddof=1) * math.sqrt(252))
        if len(returns) > 1 and np.std(returns, ddof=1) > 0
        else 0.0
    )
    peaks = np.maximum.accumulate(values)
    max_drawdown = float(np.min(values / peaks - 1))
    average_equity = float(np.mean(values))
    turnover = sum(abs(item) for item in trade_notionals) / average_equity
    return {
        "total_return": float(total_return),
        "cagr": float(cagr),
        "annualized_volatility": volatility,
        "sharpe": sharpe,
        "max_drawdown": max_drawdown,
        "turnover": float(turnover),
        "exposure": float(np.mean(exposures)),
        "trade_count": len(trade_notionals),
        "ending_equity": float(values[-1]),
    }


def run_backtest(
    bars: pl.DataFrame,
    strategy: Strategy,
    execution: ExecutionModel,
    *,
    initial_cash: float = 100_000.0,
    evaluation_start: date | None = None,
    evaluation_end: date | None = None,
) -> BacktestResult:
    if not math.isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("initial_cash must be finite and positive")
    if (evaluation_start is None) != (evaluation_end is None):
        raise ValueError(
            "evaluation_start and evaluation_end must be provided together"
        )
    if (
        evaluation_start is not None
        and evaluation_end is not None
        and evaluation_end < evaluation_start
    ):
        raise ValueError("evaluation_end must not precede evaluation_start")
    targets = strategy.targets(normalize_bars(bars))
    if targets.height <= strategy.warmup_bars:
        raise ValueError(
            f"strategy requires more than {strategy.warmup_bars} daily bars"
        )

    dates = targets.get_column("session_date").to_list()
    opens = targets.get_column("open").to_list()
    closes = targets.get_column("close").to_list()
    weights = targets.get_column("target_weight").to_list()

    start_index = strategy.warmup_bars
    end_index = len(dates)
    if evaluation_start is not None and evaluation_end is not None:
        eligible = [
            index
            for index, session_date in enumerate(dates)
            if evaluation_start <= session_date <= evaluation_end
        ]
        if not eligible:
            raise ValueError("evaluation window contains no trading sessions")
        start_index = eligible[0]
        end_index = eligible[-1] + 1
        if start_index < strategy.warmup_bars:
            raise ValueError(
                f"evaluation window requires {strategy.warmup_bars} prior daily bars"
            )

    cash = initial_cash
    quantity = 0.0
    benchmark_cash = initial_cash
    benchmark_quantity = 0.0
    equity_rows: list[dict[str, Any]] = []
    position_rows: list[dict[str, Any]] = []
    trade_rows: list[dict[str, Any]] = []
    trade_notionals: list[float] = []
    exposures: list[float] = []
    benchmark_trades: list[float] = []
    benchmark_exposures: list[float] = []
    benchmark_equities: list[float] = []

    for index in range(start_index, end_index):
        desired_long = bool(weights[index - 1])
        market_open = float(opens[index])
        if desired_long and quantity == 0:
            fill = execution.buy_price(market_open)
            quantity = cash / (fill * (1 + execution.commission(1.0)))
            notional = quantity * fill
            fee = execution.commission(notional)
            cash -= notional + fee
            trade_notionals.append(notional)
            trade_rows.append(
                {
                    "session_date": dates[index],
                    "side": "buy",
                    "quantity": quantity,
                    "fill_price": fill,
                    "notional": notional,
                    "commission": fee,
                }
            )
        elif not desired_long and quantity > 0:
            fill = execution.sell_price(market_open)
            notional = quantity * fill
            fee = execution.commission(notional)
            cash += notional - fee
            trade_notionals.append(notional)
            trade_rows.append(
                {
                    "session_date": dates[index],
                    "side": "sell",
                    "quantity": quantity,
                    "fill_price": fill,
                    "notional": notional,
                    "commission": fee,
                }
            )
            quantity = 0.0

        if index == start_index:
            fill = execution.buy_price(market_open)
            benchmark_quantity = benchmark_cash / (
                fill * (1 + execution.commission(1.0))
            )
            benchmark_notional = benchmark_quantity * fill
            benchmark_fee = execution.commission(benchmark_notional)
            benchmark_cash -= benchmark_notional + benchmark_fee
            benchmark_trades.append(benchmark_notional)

        close = float(closes[index])
        equity = cash + quantity * close
        benchmark_equity = benchmark_cash + benchmark_quantity * close
        exposure = quantity * close / equity if equity else 0.0
        benchmark_exposure = benchmark_quantity * close / benchmark_equity
        exposures.append(exposure)
        benchmark_exposures.append(benchmark_exposure)
        benchmark_equities.append(benchmark_equity)
        equity_rows.append(
            {
                "session_date": dates[index],
                "strategy_equity": equity,
                "benchmark_equity": benchmark_equity,
            }
        )
        position_rows.append(
            {
                "session_date": dates[index],
                "cash": cash,
                "quantity": quantity,
                "close": close,
                "equity": equity,
                "exposure": exposure,
            }
        )

    equities = [float(row["strategy_equity"]) for row in equity_rows]
    summary = {
        "strategy": _metrics(
            equities,
            initial_cash=initial_cash,
            trade_notionals=trade_notionals,
            exposures=exposures,
        ),
        "benchmark": _metrics(
            benchmark_equities,
            initial_cash=initial_cash,
            trade_notionals=benchmark_trades,
            exposures=benchmark_exposures,
        ),
        "sessions": len(equity_rows),
        "strategy_name": f"{strategy.name}_{strategy.version}",
    }
    trades_schema = {
        "session_date": pl.Date,
        "side": pl.String,
        "quantity": pl.Float64,
        "fill_price": pl.Float64,
        "notional": pl.Float64,
        "commission": pl.Float64,
    }
    return BacktestResult(
        summary=summary,
        equity_curve=pl.DataFrame(equity_rows),
        positions=pl.DataFrame(position_rows),
        trades=pl.DataFrame(trade_rows, schema=trades_schema),
    )
