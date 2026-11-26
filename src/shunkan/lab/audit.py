"""What is wrong with a price series before a model is scored on it.

A backtest trusts every row. A missing week, a print 93 times too big, a
close repeated for a month or a row dated on a holiday each move a Sharpe
without anyone choosing it. The audit lists them against the market's own
trading calendar (rules.sessions: NSE's from its bhavcopy dates and holiday
master, NYSE's by its holiday rules) and says what it could not judge. It
never edits the data; the store keeps every row it was given.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from shunkan.markets import Instrument
from shunkan.markets import rules

Z_SPIKE = 8.0
MIN_SPIKE = 0.05
STALE_RUN = 3
SHOW = 25


def _ranges(days: list[pd.Timestamp], market: str) -> list[dict]:
    """Missing sessions grouped into runs of consecutive sessions."""
    out = []
    for d in days:
        if out and rules.add_sessions(market, out[-1]["to_ts"], 1) == d.date():
            out[-1]["to_ts"] = d
            out[-1]["sessions"] += 1
        else:
            out.append({"from_ts": d, "to_ts": d, "sessions": 1})
    return [{"from": str(r["from_ts"].date()), "to": str(r["to_ts"].date()),
             "sessions": r["sessions"]} for r in out]


def _robust_z(r: np.ndarray) -> np.ndarray:
    med = np.nanmedian(r)
    mad = np.nanmedian(np.abs(r - med)) * 1.4826
    return (r - med) / mad if mad > 0 else np.zeros_like(r)


def audit(inst: Instrument, raw: pd.DataFrame, note: str = "") -> dict:
    """The audit of one stored series. `raw` is the store frame (date, OHLCV,
    source, captured_at and, after a union, rebased)."""
    df = raw.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    idx = pd.DatetimeIndex(df["date"])
    market = inst.market
    out: dict = {"instrument": inst.id, "symbol": inst.label(), "market": market,
                 "currency": inst.currency, "n_rows": len(df), "data": note,
                 "first": str(idx[0].date()) if len(df) else None,
                 "last": str(idx[-1].date()) if len(df) else None}
    if df.empty:
        return {**out, "verdict": "no rows"}

    src = df["source"].astype(str) if "source" in df else pd.Series(["unknown"] * len(df))
    cap = df["captured_at"].astype(str) if "captured_at" in df else pd.Series([""] * len(df))
    out["source"] = {"sources": src.value_counts().to_dict(),
                     "fetched_first": min(cap) or None, "fetched_last": max(cap) or None,
                     "captures": int(cap.nunique())}

    cal = rules.calendar(market)
    out["calendar"] = cal
    dup = idx[idx.duplicated()]
    out["duplicate_dates"] = [str(d.date()) for d in dup[:SHOW]]
    if cal["covered"] is None:
        out["gaps"] = {"judged": False, "note": f"no trading calendar for {market}"}
        out["off_calendar_rows"] = {"judged": False}
    else:
        c0, c1 = pd.Timestamp(cal["covered"][0]), pd.Timestamp(cal["covered"][1])
        lo, hi = max(idx[0], c0), min(idx[-1], c1)
        want = rules.sessions(market, lo, hi) if lo <= hi else pd.DatetimeIndex([])
        missing = want.difference(idx)
        unjudged = (pd.bdate_range(idx[0], min(idx[-1], c0 - pd.Timedelta(days=1))).difference(idx)
                    if idx[0] < c0 else pd.DatetimeIndex([]))
        runs = _ranges(list(missing), market)
        out["gaps"] = {"judged": True, "from": str(lo.date()) if lo <= hi else None,
                       "to": str(hi.date()) if lo <= hi else None, "sessions_expected": len(want),
                       "missing": len(missing), "runs": len(runs),
                       "longest": max(runs, key=lambda r: r["sessions"]) if runs else None,
                       "list": runs[:SHOW],
                       "weekdays_before_calendar": {"count": len(unjudged),
                                                    "note": f"before {cal['covered'][0]} the calendar "
                                                            "has no holidays, so these are not judged"}}
        off, special = [], []
        for d in idx:
            why = rules.closed(market, d) if rules.covers(market, d) else (
                "weekend" if d.weekday() >= 5 else None)
            if why:
                (special if "Muhurat" in why else off).append({"date": str(d.date()), "closed": why})
        out["off_calendar_rows"] = {"judged": True, "count": len(off), "list": off[:SHOW],
                                    "special_sessions": special}

    px = df[[c for c in ("open", "high", "low", "close") if c in df]].astype(float)
    close = px["close"]
    logr = np.log(close / close.shift(1)).to_numpy()
    z = _robust_z(logr)
    spikes = []
    for i in np.flatnonzero((np.abs(z) > Z_SPIKE) & (np.abs(np.expm1(logr)) > MIN_SPIKE)):
        nxt = logr[i + 1] if i + 1 < len(logr) else np.nan
        spikes.append({"date": str(idx[i].date()), "prev_close": float(close.iloc[i - 1]),
                       "close": float(close.iloc[i]), "return": float(np.expm1(logr[i])),
                       "times": float(close.iloc[i] / close.iloc[i - 1]), "z": float(z[i]),
                       "reverts_next_day": bool(np.isfinite(nxt) and np.sign(nxt) == -np.sign(logr[i])
                                                and abs(nxt) > 0.5 * abs(logr[i]))})
    spikes.sort(key=lambda s: -abs(s["z"]))
    out["spikes"] = {"rule": f"|robust z of the log return| > {Z_SPIKE:g} and a move over "
                             f"{MIN_SPIKE:.0%}; robust z = (r - median) / (1.4826 x MAD)",
                     "count": len(spikes), "list": spikes[:SHOW]}

    o = px["open"] if "open" in px else close
    h = px["high"] if "high" in px else close
    lw = px["low"] if "low" in px else close
    checks = {"missing price": px.isna().any(axis=1),
              "price at or below zero": (px <= 0).any(axis=1),
              "high below low": h < lw,
              "open or close outside high-low": (h < np.maximum(o, close) - 1e-9)
              | (lw > np.minimum(o, close) + 1e-9)}
    hit = pd.DataFrame(checks).to_numpy()
    bad = [{"date": str(idx[i].date()), "why": [k for k, m in zip(checks, hit[i]) if m]}
           for i in np.flatnonzero(hit.any(axis=1))]
    out["broken_ohlc"] = {"count": len(bad), "list": bad[:SHOW]}

    same = (close.diff() == 0).to_numpy()
    flat_bar = (px.nunique(axis=1) == 1).to_numpy()
    runs, k = [], 0
    for i in range(1, len(df) + 1):
        if i < len(df) and same[i]:
            k += 1
            continue
        if k + 1 >= STALE_RUN:
            a = i - k - 1
            runs.append({"from": str(idx[a].date()), "to": str(idx[i - 1].date()), "days": k + 1,
                         "close": float(close.iloc[a]),
                         "flat_bars": int(flat_bar[a:i].sum())})
        k = 0
    vol = df["volume"].astype(float) if "volume" in df else None
    zero_vol = int(((vol == 0) & flat_bar).sum()) if vol is not None else None
    out["stale"] = {"rule": f"the same close {STALE_RUN} or more days running", "runs": len(runs),
                    "list": sorted(runs, key=lambda r: -r["days"])[:SHOW],
                    "flat_zero_volume_bars": zero_vol}

    seams = []
    if "captured_at" in df:
        change = np.flatnonzero(cap.to_numpy()[1:] != cap.to_numpy()[:-1]) + 1
        fac = df["rebased"].astype(float).to_numpy() if "rebased" in df else np.ones(len(df))
        for i in change:
            seams.append({"date": str(idx[i].date()), "return": float(np.expm1(logr[i])),
                          "z": float(z[i]), "rebased_before": float(fac[i - 1]),
                          "rebased_after": float(fac[i])})
    out["seams"] = {"note": "where one capture of the series hands over to another (Task A "
                            "rebases each capture onto the newest by the median price ratio)",
                    "count": len(seams), "outliers": [s for s in seams if abs(s["z"]) > Z_SPIKE],
                    "list": sorted(seams, key=lambda s: -abs(s["z"]))[:SHOW]}

    issues = {"missing sessions": out["gaps"].get("missing", 0) if out["gaps"].get("judged") else 0,
              "rows off the calendar": out["off_calendar_rows"].get("count", 0),
              "spikes": len(spikes), "broken bars": len(bad), "stale runs": len(runs),
              "duplicate dates": len(dup)}
    found = [f"{v:,} {k}" for k, v in issues.items() if v]
    out["issues"] = issues
    out["verdict"] = "clean against every check" if not found else "; ".join(found)
    return out
