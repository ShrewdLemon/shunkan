"""What one would actually trade to hold an index, and the same model run on it.

An index is a number, not a position. NIFTY is held through its near-month
future, which carries a basis, rolls every month and pays the futures cost
table on every roll; the S&P 500 through SPY. The Lab still gates on the
index result; this block shows how much of it survives being traded.

Indian index futures come from the typed F&O bhavcopy store (NSE's own daily
files, 2019 on): the near-month monthly contract each day, rolled at the close
ROLL_DAYS sessions before its expiry, back-adjusted by the price ratio at each
roll so returns are the contract's own, and each roll charged as a sale of the
old contract and a purchase of the new. A contract NSE re-dated (an expiry
rule change) is followed into its new date, not rolled.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from shunkan.backtest.engine import BacktestConfig, run_backtest
from shunkan.lab import costing
from shunkan.markets import Instrument, resolve

ROLL_DAYS = 2
COLS = ["open", "high", "low", "close", "volume"]
GATE_NOTE = ("the gate stays on the index result; the tradable shows how much of it survives "
             "being traded")
SUMMARY = ("total_return", "cagr", "sharpe", "max_drawdown", "num_trades", "exposure")


def _typed(store_root: Path) -> Path:
    return Path(store_root) / "fo_bhav" / "typed"


def futures_rows(symbol: str, store_root: Path) -> pd.DataFrame | None:
    """Every FUTIDX row of `symbol` in the typed store, read as the files are.
    `px` is the close of a contract that traded that day, else NSE's daily
    settlement price: an untraded contract's close is a stale old print."""
    files = sorted(_typed(store_root).glob("*/*.parquet"))
    if not files:
        return None
    cols = ["date", "kind", "symbol", "expiry", "open", "high", "low", "close", "settle",
            "contracts", "expiry_actual"]
    parts = []
    for f in files:
        try:
            t = pq.read_table(f, columns=cols,
                              filters=[("kind", "=", "FUTIDX"), ("symbol", "=", symbol)])
        except Exception:
            continue
        if t.num_rows:
            parts.append(t.to_pandas())
    if not parts:
        return None
    df = pd.concat(parts, ignore_index=True)
    df["expiry"] = df["expiry_actual"].fillna(df["expiry"])
    px = df["close"].where((df["close"] > 0) & (df["contracts"] > 0), df["settle"])
    df["px"] = px.where(px > 0)
    return df.dropna(subset=["px"]).sort_values(["date", "expiry"]).reset_index(drop=True)


def continuous(rows: pd.DataFrame, roll_days: int = ROLL_DAYS) -> tuple[pd.DataFrame, list, dict]:
    """The near-month series, back-adjusted, with the roll dates and counts."""
    days = pd.DatetimeIndex(sorted(rows["date"].unique()))
    pos = {d: i for i, d in enumerate(days)}
    span = rows.groupby("expiry")["date"].agg(["min", "max"])
    last_day = days[-1]
    redated = {e for e, r in span.iterrows() if r["max"] < e and r["max"] < last_day
               and days.searchsorted(r["max"], side="right") < len(days)
               and days[days.searchsorted(r["max"], side="right")] <= e}
    real = span.index[~span.index.isin(list(redated))]
    monthly = set(pd.Series(real).groupby([real.year, real.month]).max())
    top = pd.Series(span.index).groupby([span.index.year, span.index.month]).max()

    def month_contract(e):
        """A real monthly, or the month's latest label before NSE re-dated it."""
        return e in monthly or (e in redated and e == top[(e.year, e.month)])
    by_day = {d: g.set_index("expiry") for d, g in rows.groupby("date")}

    def left(d, e):
        """Sessions after d up to expiry e: stored days, then weekdays past the files."""
        n = int(days.searchsorted(e, side="right")) - pos[d] - 1
        if e > last_day:
            n += int(np.busday_count(last_day.date() + pd.Timedelta(days=1), e.date()
                                     + pd.Timedelta(days=1)))
        return n

    held, out, rolls, follows = None, [], [], 0
    for d in days:
        g = by_day[d]
        if held is not None and held not in g.index:
            same = [e for e in g.index if (e.year, e.month) == (held.year, held.month) and e >= d]
            if same:
                held, follows = min(same, key=lambda e: (e not in monthly, e)), follows + 1
            else:
                held = None
        if held is None:
            cand = sorted(e for e in g.index if month_contract(e) and e >= d and left(d, e) > roll_days)
            if not cand:
                continue
            held = cand[0]
        r = g.loc[held]
        row = {"date": d, "expiry": held, **{c: float(r[c]) for c in ("open", "high", "low")},
               "close": float(r["px"]), "volume": float(r["contracts"]), "ratio": 1.0}
        if left(d, held) <= roll_days:
            nxt = sorted(e for e in g.index if month_contract(e) and e > held)
            if nxt:
                row["ratio"] = float(g.loc[nxt[0], "px"]) / row["close"]
                rolls.append(d)
                held = nxt[0]
        out.append(row)
    df = pd.DataFrame(out).set_index("date")
    df.index.name = None
    factor = np.cumprod(df["ratio"].to_numpy()[::-1])[::-1]
    for c in ("open", "high", "low", "close"):
        df[c] = df[c] * factor
    for c in ("open", "high", "low"):
        df[c] = df[c].where(df[c] > 0, df["close"])
    return df, rolls, {"rolls": len(rolls), "followed_redated": follows}


def _summary(metrics: dict) -> dict:
    return {k: metrics.get(k) for k in SUMMARY}


def block(lab, inst: Instrument, sig: pd.Series, test_index: pd.DatetimeIndex, index_test: dict,
          index_hold: dict, cut: pd.Timestamp, preset: str, settings: dict | None) -> dict:
    """The same model's TEST on the instrument one would trade, beside the index."""
    if inst.kind != "index":
        return {"instrument": inst.id, "same_as_series": True,
                "note": "the series is itself what one trades"}
    if inst.tradable is None:
        return {"instrument": None, "available": False,
                "note": f"{inst.label()} has no instrument that holds it"}
    t = resolve(inst.tradable)
    try:
        px, source, extra = series(lab, t)
    except Exception as exc:
        return {"instrument": t.id, "label": t.label(), "available": False, "note": str(exc)}
    days = px.index[(px.index >= cut)].intersection(test_index)
    if len(days) < 20:
        return {"instrument": t.id, "label": t.label(), "available": False,
                "note": f"{t.label()} has {len(days)} test days beside the index"}
    trade = px.loc[days]
    on = sig.reindex(days).fillna(0.0)
    model = costing.model_for(t, preset, settings)
    rolls = [d for d in extra.get("roll_dates", []) if d in days]
    if rolls:
        model = model.rolling(rolls)
    cfg = BacktestConfig(allow_short=False, periods_per_year=t.periods_per_year,
                         costs=None if model.flat and not model.rolls else model)
    bt = run_backtest(trade, on, cfg)
    weekly = (bt.equity / bt.equity.iloc[0]).groupby(bt.equity.index.to_period("W")).tail(1)
    hold = run_backtest(trade, pd.Series(1.0, index=days), cfg)
    return {
        "instrument": t.id, "label": t.label(), "available": True, "source": source,
        "first": str(days[0].date()), "last": str(days[-1].date()), "days": len(days),
        "signal": "the model's signal on the index, filled on the tradable at the next close",
        "roll_rule": extra.get("roll_rule"), "rolls": len(rolls),
        "test": _summary(bt.metrics()), "hold": _summary(hold.metrics()),
        "index_test": _summary(index_test), "index_hold": _summary(index_hold),
        "costs": model.table(trade.index, trade["close"].to_numpy()),
        "gate": GATE_NOTE,
        "equity": [[str(d.date()), round(float(v), 4)] for d, v in weekly.items()],
    }


def series(lab, t: Instrument) -> tuple[pd.DataFrame, str, dict]:
    """Daily bars of a tradable instrument: an NSE index future from the
    bhavcopy store, anything else through the Lab's own history."""
    if t.market == "NFO" and t.kind == "future":
        root = lab.archive.root.parent
        key = tuple((str(p), p.stat().st_mtime_ns) for p in sorted(_typed(root).glob("*/*.parquet")))
        seen = lab._tradables.get(t.id)
        hit = seen[1] if seen and seen[0] == key else None
        if hit is None:
            rows = futures_rows(t.code, root)
            if rows is None or rows.empty:
                raise ValueError(f"no {t.code} futures in the F&O bhavcopy store "
                                 f"({_typed(root)}); run `shunkan fo-store`")
            df, rolls, info = continuous(rows)
            rule = (f"near-month monthly contract, rolled at the close {ROLL_DAYS} sessions before "
                    "expiry, ratio back-adjusted; re-dated contracts followed "
                    f"({info['followed_redated']} times)")
            hit = (df[COLS], "NSE F&O bhavcopy store (FUTIDX)", {"roll_dates": rolls, "roll_rule": rule})
            lab._tradables[t.id] = (key, hit)
        return hit
    px, note = lab.history(t.id)
    return px, note, {}
