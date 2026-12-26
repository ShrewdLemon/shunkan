"""Which securities an exchange lists, from its own contract master.

The broker's instrument dump for NSE and BSE is archived in the store every
day (store/instruments/<EXCHANGE>/<day>.parquet). It is the one local answer
to "does NSE list INFY?" that is not a guess from an empty Yahoo reply: Yahoo
answers an unknown ticker and a hiccup with the same empty frame.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

FRESH_DAYS = 10
_cache: dict[Path, tuple[float, frozenset[str]]] = {}


def _root(root: Path | None) -> Path:
    if root is not None:
        return Path(root)
    from shunkan.store.store import STORE_DIR

    return STORE_DIR


def _codes(path: Path, market: str) -> frozenset[str]:
    mtime = path.stat().st_mtime
    hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    df = pd.read_parquet(path, columns=["tradingsymbol", "segment"])
    syms = df.loc[df["segment"].astype(str).str.upper() == market, "tradingsymbol"].astype(str)
    out = set(syms.str.upper())
    for s in list(out):
        head, _, series = s.rpartition("-")
        if head and series.isalpha() and len(series) <= 2:
            out.add(head)
    codes = frozenset(out)
    _cache[path] = (mtime, codes)
    return codes


def lists(market: str, code: str, root: Path | None = None) -> tuple[bool, str] | None:
    """(listed, day of the master) for an NSE or BSE equity code, None when
    no master is kept. A master older than FRESH_DAYS still says yes, but its
    no is no answer: the security may have listed since."""
    market = str(market).upper()
    if market not in ("NSE", "BSE"):
        return None
    folder = _root(root) / "instruments" / market
    try:
        days = sorted(folder.glob("*.parquet"))
        if not days:
            return None
        path = days[-1]
        codes = _codes(path, market)
    except Exception:
        return None
    ok = str(code).strip().upper() in codes
    try:
        age = (date.today() - date.fromisoformat(path.stem)).days
    except ValueError:
        age = FRESH_DAYS + 1
    if not ok and age > FRESH_DAYS:
        return None
    return ok, path.stem
