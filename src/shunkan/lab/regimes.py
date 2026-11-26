"""A test period split where the market's rules changed.

A model tested over 2020-2026 on NIFTY was tested across three STT rates, a
cut to one weekly expiry, upfront option margins and a move of every expiry
from Thursday to Tuesday. A Sharpe that lives in one of those regimes is a
different claim from one that holds in all of them. The split dates come
from the rules registry (rows marked `regime`); a span shorter than a quarter
is shown but flagged, because a Sharpe on it says little.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from shunkan.analytics import stats
from shunkan.markets import rules

TINY = 63


def _span(r: pd.Series, h: pd.Series, periods: int) -> dict:
    n = len(r)
    ok = n >= 2
    return {"days": n,
            "return": float(np.prod(1.0 + r.to_numpy()) - 1.0) if n else None,
            "sharpe": stats.sharpe(r, periods_per_year=periods) if ok else None,
            "hold_return": float(np.prod(1.0 + h.to_numpy()) - 1.0) if n else None,
            "hold_sharpe": stats.sharpe(h, periods_per_year=periods) if ok else None,
            "tiny": n < TINY}


def table(market: str, returns: pd.Series, hold: pd.Series, periods: int = 252) -> dict:
    """Test return and Sharpe of the model and of holding, per span between
    the market's dated rule changes."""
    name = rules.registry(market)
    out = {"market": market, "registry": name, "tiny_days": TINY, "rows": []}
    if name is None:
        out["note"] = f"no dated rules registry for {market}; the test period is one span"
    if not len(returns):
        return out
    idx = pd.DatetimeIndex(returns.index)
    ev = rules.events(market, idx[0] + pd.Timedelta(days=1), idx[-1]) if name else []
    cuts = [(idx[0], None)] + [(pd.Timestamp(e["date"]), e) for e in ev]
    for k, (start, e) in enumerate(cuts):
        end = cuts[k + 1][0] if k + 1 < len(cuts) else None
        mask = (idx >= start) & (idx < end) if end is not None else idx >= start
        r, h = returns[mask], hold.reindex(idx[mask]).fillna(0.0)
        if not len(r):
            continue
        out["rows"].append({"from": str(r.index[0].date()), "to": str(r.index[-1].date()),
                            "opens_with": e["titles"] if e else ["start of the test period"],
                            "rule_rows": e["ids"] if e else [], **_span(r, h, periods)})
    return out
