"""What a position is worth if the underlying, the vol and the calendar move: a Black-76 grid.

Each leg is priced on its own forward and its own IV; a spot shift moves every forward by the
same fraction, an IV shift adds the same vol points to every leg (a parallel move, the honest
default when nothing says how the smile would move), and days forward shorten each leg's time.
A leg that expires inside the horizon is worth its intrinsic. Each leg is discounted at its own
rate: read from the store, the repo its IV was solved with (else the centre would not reprice to
the close); otherwise the request's rate. The centre cell is today's mark, so P&L there is zero
by construction.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from shunkan.derivatives import black76

SPOT_PCT = (-10, -5, -3, -2, -1, 0, 1, 2, 3, 5, 10)
IV_PTS = (-5, -2, 0, 2, 5, 10)
DAYS = (0, 1, 3, 7)


def _legs(legs: list[dict], forward: float, today: date, rate: float = 0.0) -> list[dict]:
    out = []
    for i, leg in enumerate(legs):
        right = str(leg.get("right", "")).upper()
        if right not in ("CE", "PE"):
            raise ValueError(f"leg {i}: right must be CE or PE")
        qty = int(leg.get("qty", 0))
        if qty == 0:
            raise ValueError(f"leg {i}: qty must be a non-zero integer")
        if leg.get("strike") is None:
            raise ValueError(f"leg {i}: needs strike")
        if leg.get("iv") is None:
            raise ValueError(f"leg {i}: needs iv (a fraction) with a forward; give symbol and date "
                             "to read it from the stored chain")
        k = float(leg["strike"])
        iv = float(leg["iv"])
        if not (k > 0 and 0 < iv < 5):
            raise ValueError(f"leg {i}: needs strike > 0 and iv as a fraction in (0, 5)")
        if "days" in leg:
            days = float(leg["days"])
        elif "expiry" in leg:
            days = float((pd.Timestamp(leg["expiry"]).date() - today).days)
        else:
            raise ValueError(f"leg {i}: needs expiry or days")
        fwd = float(leg.get("forward", forward))
        r = float(leg["rate"]) if leg.get("rate") is not None else rate
        out.append({"right": right, "qty": qty, "strike": k, "iv": iv, "days": days, "forward": fwd,
                    "rate": r,
                    "premium": float(leg["premium"]) if leg.get("premium") is not None else None})
    if not out:
        raise ValueError("a scenario needs at least one leg")
    return out


def _value(legs, spot_mult: float, iv_add: float, ahead: float) -> float:
    total = 0.0
    for L in legs:
        d = L["days"] - ahead
        f = L["forward"] * spot_mult
        if d <= 0:
            v = max(f - L["strike"], 0.0) if L["right"] == "CE" else max(L["strike"] - f, 0.0)
        else:
            t = d / 365.0
            sig = max(L["iv"] + iv_add, black76.VOL_LO)
            v = float(black76.price(f, L["strike"], t, np.exp(-L["rate"] * t), sig, L["right"] == "CE"))
        total += L["qty"] * v
    return total


def grid(legs: list[dict], forward: float, multiplier: float = 1.0, rate: float = 0.0,
         spot_pct=SPOT_PCT, iv_pts=IV_PTS, days=DAYS, today: date | None = None) -> dict:
    """P&L of the position over spot % x IV points, one matrix per day forward."""
    if not forward > 0:
        raise ValueError("forward must be positive")
    today = today or date.today()
    L = _legs(legs, forward, today, rate)
    base = _value(L, 1.0, 0.0, 0.0)
    mats = []
    for ahead in days:
        mats.append({"days_forward": ahead, "pnl": [
            [round((_value(L, 1 + s / 100.0, v / 100.0, ahead) - base) * multiplier, 6)
             for s in spot_pct] for v in iv_pts]})
    g = {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    for leg in L:
        if leg["days"] <= 0:
            continue
        t = leg["days"] / 365.0
        gr = black76.greeks(leg["forward"], leg["strike"], t, np.exp(-leg["rate"] * t), leg["iv"],
                            leg["right"] == "CE")
        for k in g:
            g[k] += leg["qty"] * float(gr[k]) * multiplier
    entry = None
    if all(leg["premium"] is not None for leg in L):
        entry = sum(leg["qty"] * leg["premium"] for leg in L)
    return {"forward": forward, "rate": rate, "leg_rates": [leg["rate"] for leg in L],
            "multiplier": multiplier,
            "mark": base * multiplier, "entry_value": None if entry is None else entry * multiplier,
            "pnl_vs_entry": None if entry is None else (base - entry) * multiplier,
            "spot_pct": list(spot_pct), "iv_pts": list(iv_pts), "matrices": mats,
            "greeks_at_centre": g,
            "rows": "iv_pts", "cols": "spot_pct",
            "method": "Black-76 per leg on its own forward and IV; parallel IV shift; legs past "
                      "expiry at intrinsic; P&L against today's mark"}


def from_store(symbol: str, day, legs: list[dict], root=None, **kw) -> dict:
    """Fill each leg's forward and IV from that day's stored IV panel, then grid() it."""
    from shunkan.lab.options import data

    for i, leg in enumerate(legs):
        for f in ("right", "strike", "expiry"):
            if leg.get(f) is None:
                raise ValueError(f"leg {i}: needs {f} to find it in the stored chain")
    d = pd.Timestamp(day).date()
    rows, src = data.iv_rows(symbol, d, d, root, greeks=False)
    filled = []
    fwd0 = None
    for i, leg in enumerate(legs):
        e = pd.Timestamp(leg["expiry"]).normalize()
        right = str(leg["right"]).upper()
        hit = rows[(rows["expiry"].dt.normalize() == e) & (rows["strike"] == float(leg["strike"]))
                   & (rows["right"] == right)]
        if hit.empty or not np.isfinite(hit["iv"].iloc[0]):
            raise ValueError(f"leg {i}: no traded {symbol} {right} {leg['strike']:g} "
                             f"{e.date()} with an IV on {d}")
        r = hit.iloc[0]
        fwd0 = fwd0 or float(r["forward"])
        t, df = float(r["t"]), float(r["df"])
        extra = {}
        if t > 0 and np.isfinite(df) and df > 0:
            extra = {"days": t * 365.0, "rate": -np.log(df) / t}
        filled.append({**leg, **extra, "iv": float(leg.get("iv") or r["iv"]), "forward": float(r["forward"]),
                       "premium": leg.get("premium", float(r["close"]))})
    out = grid(filled, fwd0, today=d, **kw)
    return {**out, "symbol": symbol.upper(), "date": str(d), "source": src["source"],
            "method": out["method"] + "; each leg discounted at the repo its stored IV was solved with"}
