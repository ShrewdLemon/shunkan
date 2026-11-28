"""Implied-vol surfaces: what the closes said, a SABR smile per expiry, a grid a 3D view can draw.

A surface point is one traded out-of-the-money option (calls at or above the forward, puts below):
the in-the-money side of a strike barely trades and its IV is the same number by parity, only
noisier. Every point is a real close; the SABR fit is a model of them and carries its residuals.
The grid is that model on log-moneyness x days to expiry: across expiries it interpolates total
variance between fitted expiries and never extrapolates past the first or last one.

History is computed from the points, not from fits: thousands of fits per symbol would make a
history call take minutes, and the four numbers it keeps (ATM IV, 25-delta risk reversal and
butterfly, 30/60-day term slope) read straight off interpolated quotes.
"""

from __future__ import annotations

import math
from datetime import date
from functools import lru_cache

import numpy as np
import pandas as pd

from shunkan.derivatives import black76
from shunkan.derivatives.sabr import calibrate_sabr, sabr_iv
from shunkan.lab.options import data

GRID_K = np.round(np.linspace(-0.15, 0.15, 29), 4)
GRID_DTE = (7, 14, 30, 60, 90, 180, 365)
HIST_DTE = (30, 60)
# Below 2 delta a close is a few ticks and one tick moves its IV by points; on NIFTY weeklies
# those wings took the fit error from about 0.2 to 2 vol points. They stay in the raw points.
FIT_MIN_DELTA = 0.02
POINT_COLS = ["expiry", "t", "forward", "df", "strike", "right", "iv", "delta", "oi"]


def _f(x):
    return float(x) if x is not None and np.isfinite(x) else None


def otm_points(rows: pd.DataFrame) -> pd.DataFrame:
    """OTM side per strike, IV solved, T > 0. Works on fo_iv rows or a live-chain frame."""
    if rows.empty:
        return pd.DataFrame(columns=POINT_COLS + ["k", "dte"])
    r = rows
    if "code" in r:
        r = r[r["code"] == black76.OK]
    r = r[np.isfinite(r["iv"]) & (r["t"] > 0) & np.isfinite(r["forward"]) & (r["forward"] > 0)]
    otm = np.where(r["right"] == "CE", r["strike"] >= r["forward"], r["strike"] < r["forward"])
    r = r[otm].copy()
    r["k"] = np.log(r["strike"] / r["forward"])
    r["dte"] = np.round(r["t"] * 365.0).astype(int)
    if "delta" not in r:
        g = black76.greeks(r["forward"], r["strike"], r["t"], r["df"], r["iv"], r["right"] == "CE")
        r["delta"] = g["delta"]
    if "oi" not in r:
        r["oi"] = 0
    return r.sort_values(["expiry", "strike"]).reset_index(drop=True)


def _fit(g: pd.DataFrame, beta: float) -> dict:
    fwd, t = float(g["forward"].iloc[0]), float(g["t"].iloc[0])
    out = {"expiry": str(pd.Timestamp(g["expiry"].iloc[0]).date()), "dte": int(round(t * 365)),
           "t": t, "forward": fwd, "points": int(len(g)),
           "k_min": float(g["k"].min()), "k_max": float(g["k"].max())}
    wing = g["delta"].abs() < FIT_MIN_DELTA
    if (~wing).sum() >= 6:
        g = g[~wing]
        out["wing_points_left_out"] = int(wing.sum())
    try:
        fit = calibrate_sabr(fwd, g["strike"].to_numpy(), g["iv"].to_numpy(), t, beta=beta,
                             weights=np.maximum(g["oi"].to_numpy(dtype=float), 0.0) + 1.0)
    except ValueError as exc:
        return {**out, "fit": None, "why": str(exc)}
    out["fit"] = {"alpha": fit.alpha, "beta": fit.beta, "rho": fit.rho, "nu": fit.nu,
                  "rmse_vol_pts": fit.rmse_vol_points, "max_err_vol_pts": fit.max_error_vol_points,
                  "quality": fit.quality, "n_used": fit.n_used, "warnings": fit.warnings,
                  "method": fit.method}
    return out


def _model_iv(e: dict, k) -> np.ndarray:
    f = e["fit"]
    return sabr_iv(e["forward"], e["forward"] * np.exp(np.asarray(k, float)), e["t"],
                   f["alpha"], f["beta"], f["rho"], f["nu"])


def grid(expiries: list[dict], ks=GRID_K, dtes=GRID_DTE) -> dict:
    """SABR IV on ks x dtes. Between two fitted expiries: total variance linear in T at fixed k."""
    fitted = sorted([e for e in expiries if e.get("fit")], key=lambda e: e["t"])
    ks = np.asarray(ks, float)
    rows = []
    for dte in dtes:
        t = dte / 365.0
        if not fitted or t < fitted[0]["t"] - 1e-9 or t > fitted[-1]["t"] + 1e-9:
            rows.append([None] * len(ks))
            continue
        hi = next(i for i, e in enumerate(fitted) if e["t"] >= t - 1e-9)
        if abs(fitted[hi]["t"] - t) < 1e-9 or hi == 0:
            iv = _model_iv(fitted[hi], ks)
        else:
            a, b = fitted[hi - 1], fitted[hi]
            wa = (b["t"] - t) / (b["t"] - a["t"])
            w = wa * _model_iv(a, ks) ** 2 * a["t"] + (1 - wa) * _model_iv(b, ks) ** 2 * b["t"]
            iv = np.sqrt(np.maximum(w, 0.0) / t)
        rows.append([_f(v) for v in iv])
    by_expiry = {"k": [float(k) for k in ks], "dte": [e["dte"] for e in fitted],
                 "expiry": [e["expiry"] for e in fitted],
                 "k_min": [e.get("k_min") for e in fitted], "k_max": [e.get("k_max") for e in fitted],
                 "iv": [[_f(v) for v in _model_iv(e, ks)] for e in fitted]}
    return {"k": [float(k) for k in ks], "dte": list(dtes), "iv": rows, "by_expiry": by_expiry,
            "axis": "k = ln(strike / forward); iv as a fraction; None outside the fitted expiries; "
                    "by_expiry rows are the SABR fit on the whole k grid, k_min/k_max the "
                    "expiry's quoted OTM range (all its points, wings included)"}


def build(points: pd.DataFrame, beta: float = 0.5) -> dict:
    """Raw points, one SABR fit per expiry and the grid, from otm_points()."""
    expiries = [_fit(g, beta) for _, g in points.groupby("expiry", sort=True)]
    raw = [{"expiry": str(pd.Timestamp(r.expiry).date()), "dte": int(r.dte), "strike": float(r.strike),
            "k": float(r.k), "right": r.right, "iv": float(r.iv), "delta": _f(r.delta),
            "oi": _f(float(r.oi))} for r in points.itertuples()]
    return {"points": raw, "expiries": expiries, "grid": grid(expiries)}


def for_day(symbol: str, day=None, root=None, beta: float = 0.5) -> dict:
    """The stored NSE surface on `day` (latest stored session when None)."""
    sym = symbol.upper()
    days = data.sessions(None, day, root)
    if not days:
        raise data.NoOptionData(f"no stored option session on or before {day}")
    d = days[-1] if day is None else pd.Timestamp(day).date()
    if d not in days:
        raise data.NoOptionData(f"{d} is not a stored F&O session; nearest before is {days[-1]}")
    rows, src = data.iv_rows(sym, d, d, root)
    pts = otm_points(rows)
    if pts.empty:
        raise data.NoOptionData(f"no traded {sym} options with an IV on {d}")
    return {"symbol": sym, "date": str(d), "source": src["source"], "verified": src["verified"],
            "history": "stored", **build(pts, beta)}


def _interp(x: np.ndarray, y: np.ndarray, at: float) -> float:
    o = np.argsort(x)
    x, y = x[o], y[o]
    if len(x) < 2 or at < x[0] or at > x[-1]:
        return math.nan
    return float(np.interp(at, x, y))


def _expiry_stats(g: pd.DataFrame) -> tuple[float, float, float, float]:
    """(t, atm iv, 25d call iv, 25d put iv) from one expiry's OTM points."""
    t = float(g["t"].iloc[0])
    atm = _interp(g["k"].to_numpy(), g["iv"].to_numpy(), 0.0)
    c = g[g["right"] == "CE"]
    p = g[g["right"] == "PE"]
    c25 = _interp(c["delta"].to_numpy(), c["iv"].to_numpy(), 0.25) if len(c) > 1 else math.nan
    p25 = _interp(p["delta"].to_numpy(), p["iv"].to_numpy(), -0.25) if len(p) > 1 else math.nan
    return t, atm, c25, p25


def _cm(stats: list[tuple], col: int, dte: int) -> float:
    """Constant-maturity value: total variance linear in T between bracketing expiries."""
    t = dte / 365.0
    s = [(r[0], r[col]) for r in stats if np.isfinite(r[col])]
    s.sort()
    for (ta, va), (tb, vb) in zip(s, s[1:]):
        if ta <= t <= tb:
            w = (tb - t) / (tb - ta) if tb > ta else 1.0
            var = w * va * va * ta + (1 - w) * vb * vb * tb
            return math.sqrt(var / t) if var > 0 else math.nan
    return math.nan


def history_frame(rows: pd.DataFrame) -> pd.DataFrame:
    pts = otm_points(rows)
    pts = pts[pts["dte"] >= 2]
    out = []
    for d, day in pts.groupby("date", sort=True):
        stats = [_expiry_stats(g) for _, g in day.groupby("expiry", sort=True)]
        a30, a60 = _cm(stats, 1, HIST_DTE[0]), _cm(stats, 1, HIST_DTE[1])
        c30, p30 = _cm(stats, 2, HIST_DTE[0]), _cm(stats, 3, HIST_DTE[0])
        out.append({"date": pd.Timestamp(d).normalize(), "atm_iv_30d": a30, "atm_iv_60d": a60,
                    "rr25_30d": c30 - p30, "bf25_30d": 0.5 * (c30 + p30) - a30,
                    "term_slope_30_60": a60 - a30})
    return pd.DataFrame(out)


@lru_cache(maxsize=8)
def _history(symbol: str, start, end, stamp: str, root) -> pd.DataFrame:
    rows, src = data.iv_rows(symbol, start, end, root, greeks=True)
    f = history_frame(rows)
    f.attrs["source"] = src["source"]
    return f


def history(symbol: str, start=None, end=None, root=None) -> dict:
    sym = symbol.upper()
    days = data.sessions(start, end, root)
    if not days:
        raise data.NoOptionData(f"no stored option sessions for {sym} in that range")
    f = _history(sym, days[0], days[-1], f"{len(days)}:{days[-1]}", root)
    cols = ["atm_iv_30d", "atm_iv_60d", "rr25_30d", "bf25_30d", "term_slope_30_60"]
    return {"symbol": sym, "first": str(days[0]), "last": str(days[-1]), "source": f.attrs.get("source"),
            "definitions": {
                "atm_iv_30d": "IV at the forward, 30 calendar days constant maturity",
                "rr25_30d": "25-delta call IV minus 25-delta put IV, 30 days",
                "bf25_30d": "mean of 25-delta call and put IV minus ATM IV, 30 days",
                "term_slope_30_60": "60-day ATM IV minus 30-day ATM IV"},
            "dates": [str(d.date()) for d in f["date"]] if len(f) else [],
            **{c: [_f(v) for v in f[c]] if len(f) else [] for c in cols}}


# -- US: a live chain, no stored history ---------------------------------------------------------


def live_frame(symbol: str, max_expiries: int = 8, ticker=None) -> tuple[pd.DataFrame, dict]:
    """Live US chain from Yahoo as surface rows: IV solved here from bid/ask mids, forward by
    put-call parity on the three strikes whose call and put mids are closest. The discount rate
    is assumed 0 (no US rate series is stored), which moves a 60-day forward by well under a
    percent of the spread between the two."""
    from shunkan.data.provider import is_offline

    if is_offline() and ticker is None:
        raise data.NoOptionData("offline mode: a US surface needs a live chain")
    if ticker is None:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
    exps = list(getattr(ticker, "options", ()) or ())[:max_expiries]
    if not exps:
        raise data.NoOptionData(f"Yahoo lists no option expiries for {symbol}")
    today = pd.Timestamp(date.today())
    frames = []
    for e in exps:
        ch = ticker.option_chain(e)
        t = (pd.Timestamp(e) - today).days / 365.0
        if t <= 0:
            continue
        legs = []
        for right, side in (("CE", ch.calls), ("PE", ch.puts)):
            if side is None or side.empty:
                continue
            bid = pd.to_numeric(side.get("bid"), errors="coerce")
            ask = pd.to_numeric(side.get("ask"), errors="coerce")
            ok = (bid > 0) & (ask >= bid)
            legs.append(pd.DataFrame({"strike": side["strike"].astype(float)[ok],
                                      "right": right, "mid": ((bid + ask) / 2)[ok],
                                      "oi": pd.to_numeric(side.get("openInterest"), errors="coerce")
                                      .fillna(0)[ok]}))
        if len(legs) < 2:
            continue
        both = legs[0].merge(legs[1], on="strike", suffixes=("_c", "_p"))
        if both.empty:
            continue
        both["gap"] = (both["mid_c"] - both["mid_p"]).abs()
        top = both.nsmallest(3, "gap")
        fwd = float(np.median(top["strike"] + top["mid_c"] - top["mid_p"]))
        rows = pd.concat(legs, ignore_index=True)
        rows["expiry"] = pd.Timestamp(e)
        rows["t"], rows["forward"], rows["df"] = t, fwd, 1.0
        frames.append(rows)
    if not frames:
        raise data.NoOptionData(f"no two-sided US quotes for {symbol}")
    f = pd.concat(frames, ignore_index=True)
    iv, code = black76.implied_vol(f["mid"], f["forward"], f["strike"], f["t"], f["df"], f["right"] == "CE")
    f["iv"], f["code"] = iv, code
    return f, {"source": "Yahoo live chain (bid/ask mids), discount rate assumed 0",
               "history": "live chain, no stored history"}


def live(symbol: str, beta: float = 0.5, ticker=None) -> dict:
    f, src = live_frame(symbol, ticker=ticker)
    pts = otm_points(f)
    if pts.empty:
        raise data.NoOptionData(f"no solvable US quotes for {symbol}")
    return {"symbol": symbol.upper(), "date": str(date.today()), "verified": False, **src,
            **build(pts, beta)}
