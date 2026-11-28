"""NSE option charges on each fill's own day, from the dated rules registry (markets/rules).

Per fill: STT on the sold premium, the exchange transaction charge (a symbol's dated waiver
replaces it while in force), IPFT, the SEBI fee, stamp duty on the bought premium, and GST on
brokerage, exchange charge, IPFT and SEBI fee. An exercised long pays STT on the base its row
names: the settlement value until 2-Sep-2019, the intrinsic value from 3-Sep-2019.

Brokerage is a broker's price, not a rule: Rs 20 an order (backtest/costs.py), labelled. A day
before a series' first registry row is charged at that row, labelled; a series the registry
lacks falls back to the costs.py schedule, labelled. The registry's option rows are NSE's
index-option rows; a stock option is charged on them, labelled.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache

import pandas as pd

from shunkan.backtest import costs
from shunkan.markets import rules

MARKET = "NSE"
KEYS = {"stt": "stt:index_options", "exercise": "stt:index_options_exercise",
        "txn": "txn:index_options", "ipft": "ipft:index_options", "stamp": "stamp:index_options",
        "sebi": "sebi_fee", "gst": "gst"}
FALLBACK = {"stt": "stt_sell_premium", "exercise": "stt_exercise_intrinsic",
            "txn": "exchange_txn_premium", "ipft": "ipft_premium", "stamp": "stamp_duty_buy",
            "sebi": "sebi_turnover", "gst": "gst"}
BROKERAGE = costs.JUL_2020.brokerage_per_order
NAME = ("NSE option charges from the dated rules registry on each fill's day; brokerage "
        f"Rs {BROKERAGE:g} an order (backtest/costs.py)")


def rates(day, symbol: str, notes: set) -> dict:
    """Each rate in force on `day`, the exercise STT base, and the registry rows behind them."""
    out, said = _rates(pd.Timestamp(day).date(), symbol.upper())
    notes.update(said)
    return dict(out)


@lru_cache(maxsize=None)
def _rates(d: date, symbol: str) -> tuple[dict, tuple[str, ...]]:
    out: dict = {"rows": []}
    notes: set = set()
    for name, key in KEYS.items():
        r = rules.current(MARKET, key, d)
        if r is None:
            r = rules.first(MARKET, key)
            if r is not None and d < date.fromisoformat(r["effective_from"]):
                notes.add(f"{key}: days before its first registry row ({r['effective_from']}) "
                          f"charged at {r['id']} (assumed)")
        if r is None or r.get("rate") is None:
            notes.add(f"{key}: no registry row, charged from the backtest/costs.py schedule (assumed)")
            out[name] = getattr(costs.schedule_on(max(d, costs.SOURCED_FROM), strict=True), FALLBACK[name])
            if name == "exercise":
                out["exercise_base"] = "intrinsic"
            continue
        out[name] = float(r["rate"])
        out["rows"].append(r["id"])
        if name == "exercise":
            out["exercise_base"] = "settlement" if r.get("unit") == "settlement_value" else "intrinsic"
    w = rules.current(MARKET, f"txn:waiver:{symbol}", d)
    if w is not None and w.get("rate") is not None:
        out["txn"] = float(w["rate"])
        out["rows"].append(w["id"])
    return out, tuple(sorted(notes))


def india(symbol: str, stock: bool = False):
    """charge(day, [(side, premium, units)], [(intrinsic, units, settlement)], notes) -> rupees."""

    def charge(day, legs, exercised, notes: set) -> float:
        if stock:
            notes.add("stock options charged at the registry's index-option rows (assumed: the "
                      "registry has no stock-option rows)")
        notes.add(f"brokerage Rs {BROKERAGE:g} an order (a broker's price, not a rule; assumed)")
        r = rates(day, symbol, notes)
        total = 0.0
        for side, prem, units in legs:
            turn = prem * units
            fees = BROKERAGE + (r["txn"] + r["ipft"] + r["sebi"]) * turn
            total += fees + r["gst"] * fees
            total += r["stt"] * turn if side == "SELL" else r["stamp"] * turn
        for intrinsic, units, settle in exercised:
            base = settle if r["exercise_base"] == "settlement" else intrinsic
            total += r["exercise"] * base * units
        return total

    return charge
