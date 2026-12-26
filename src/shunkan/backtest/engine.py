"""Vectorized backtesting engine.

The engine takes a target-position signal series (-1, 0, +1 per bar) and
turns it into an equity curve in pure numpy — no per-bar Python loop — so a
10-year daily backtest completes in well under a millisecond and parameter
sweeps over thousands of combinations stay interactive.

Execution model:
- Signals are computed on bar close; fills happen on the NEXT bar's close
  (`fill_lag=1`) to avoid look-ahead bias. The position then earns from the
  fill close onward, so the equity curve and the trade list agree.
- `fill_lag=0` fills at the signal bar's own close. Only for callers that
  already delayed the signal themselves (the desk lab's rule does).
- Commission is charged per side as a fraction of traded notional.
- Slippage is modeled as an additional fractional cost per side.
- `costs`, when set, replaces both with a dated cost model (lab.costing): a
  buy and a sell fraction for each fill's own trade date, plus the cost of
  rolling a held future where the series rolls.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from shunkan.backtest.result import BacktestResult, Trade


@dataclass
class BacktestConfig:
    initial_cash: float = 1_000_000.0  # in the instrument's own currency
    commission: float = 0.0005  # 5 bps per side
    slippage: float = 0.0005  # 5 bps per side
    allow_short: bool = True
    fill_lag: int = 1  # bars from the signal close to the fill close
    periods_per_year: int = 252  # bars a year, for every annualised number: crypto 365, FX 260
    costs: object | None = None  # a lab.costing.CostModel; None charges commission + slippage


def run_backtest(
    prices: pd.DataFrame,
    signal: pd.Series,
    config: BacktestConfig | None = None,
    symbol: str = "?",
    strategy_name: str = "custom",
    params: dict | None = None,
) -> BacktestResult:
    """Run a vectorized backtest.

    prices: DataFrame with at least a 'close' column (case-insensitive).
    signal: target position per bar in {-1, 0, +1}, indexed like prices.
    """
    cfg = config or BacktestConfig()
    t0 = time.perf_counter()

    close = _close_series(prices)
    sig = signal.reindex(close.index).fillna(0.0).clip(-1, 1)
    if not cfg.allow_short:
        sig = sig.clip(lower=0)

    lag = int(cfg.fill_lag)
    if lag < 0:
        raise ValueError(f"fill_lag must be >= 0, got {cfg.fill_lag}")
    # filled[t]: position after the fill at bar t's close. pos[t]: held through bar t.
    filled = sig.shift(lag).fillna(0.0) if lag else sig
    pos = filled.shift(1).fillna(0.0)

    bar_ret = close.pct_change().fillna(0.0).to_numpy()
    pos_arr = pos.to_numpy()

    ch = cfg.costs.charges(close.index, close.to_numpy()) if cfg.costs is not None else None
    if ch is None:
        # Cost charged when position changes, proportional to traded size.
        turnover = np.abs(np.diff(pos_arr, prepend=0.0))
        cost_rate = cfg.commission + cfg.slippage
        strat_ret = pos_arr * bar_ret - turnover * cost_rate
    else:
        cost_rate = ch
        buy, sell = ch.at_bars()
        step = np.diff(pos_arr, prepend=0.0)
        strat_ret = pos_arr * bar_ret - np.clip(step, 0.0, None) * buy - np.clip(-step, 0.0, None) * sell
        if ch.roll is not None:
            held = np.minimum(np.abs(pos_arr), np.abs(np.concatenate([[0.0], pos_arr[:-1]])))
            strat_ret = strat_ret - held * np.concatenate([ch.roll[:1], ch.roll[:-1]])

    equity_arr = cfg.initial_cash * np.cumprod(1.0 + strat_ret)
    equity = pd.Series(equity_arr, index=close.index, name="equity")
    returns = pd.Series(strat_ret, index=close.index, name="returns")

    trades = _extract_trades(close, filled, cost_rate)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    return BacktestResult(
        symbol=symbol,
        strategy_name=strategy_name,
        params=params or {},
        equity=equity,
        positions=pos,
        returns=returns,
        trades=trades,
        initial_cash=cfg.initial_cash,
        elapsed_ms=elapsed_ms,
        periods_per_year=cfg.periods_per_year,
    )


def _close_series(prices: pd.DataFrame) -> pd.Series:
    cols = {c.lower(): c for c in prices.columns}
    if "close" not in cols:
        raise ValueError(f"prices must contain a 'close' column, got {list(prices.columns)}")
    return prices[cols["close"]].astype(float)


def _extract_trades(close: pd.Series, filled: pd.Series, cost_rate) -> list[Trade]:
    """Round trips from the post-fill position series: a change at bar i fills at close[i]."""
    pos_arr = filled.to_numpy()
    change_idx = np.flatnonzero(np.diff(pos_arr, prepend=0.0) != 0)

    trades: list[Trade] = []
    open_idx: int | None = None
    open_dir = 0
    for i in change_idx:
        new = pos_arr[i]
        if open_idx is not None and new != open_dir:
            trades.append(_make_trade(close, open_idx, i, open_dir, cost_rate))
            open_idx = None
            open_dir = 0
        if new != 0 and open_idx is None:
            open_idx = i
            open_dir = int(np.sign(new))
    # An entry filled at the very last close held no bar: not a trade.
    if open_idx is not None and open_idx < len(close) - 1:
        trades.append(_make_trade(close, open_idx, len(close) - 1, open_dir, cost_rate))
    return trades


def _make_trade(close: pd.Series, entry_i: int, exit_i: int, direction: int, cost_rate) -> Trade:
    """`cost_rate` is a flat fraction a side, or dated Charges: the entry pays
    its side on its own date, the exit its side on its date, and each roll
    in between the roll cost."""
    entry_price = float(close.iloc[entry_i])
    exit_price = float(close.iloc[exit_i])
    gross = direction * (exit_price / entry_price - 1.0)
    if isinstance(cost_rate, float | int):
        net = gross - 2.0 * cost_rate
    else:
        legs = (cost_rate.buy, cost_rate.sell)
        opened, shut = legs if direction > 0 else legs[::-1]
        rolls = 0.0 if cost_rate.roll is None else float(cost_rate.roll[entry_i + 1:exit_i].sum())
        net = gross - float(opened[entry_i]) - float(shut[exit_i]) - rolls
    return Trade(
        entry_time=close.index[entry_i].to_pydatetime()
        if hasattr(close.index[entry_i], "to_pydatetime")
        else close.index[entry_i],
        exit_time=close.index[exit_i].to_pydatetime()
        if hasattr(close.index[exit_i], "to_pydatetime")
        else close.index[exit_i],
        direction=direction,
        entry_price=entry_price,
        exit_price=exit_price,
        return_pct=net,
        bars_held=exit_i - entry_i,
    )
