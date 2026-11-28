"""Where the options lab reads its history: the stored NSE IV panel, its typed F&O rows, the
index close. Nothing here fetches; a market with no stored option history says so.

fo_iv.read() trusts a stored month only while the raw bhavcopy zips behind it are on disk and
unchanged. A store copied without its raw zips (a second machine, a test home) has every month
"stale" and would try to recompute from zips that are not there, so when no raw session is on
disk the stored months are read as they are, checked against the IV manifest's own file stamp,
and the source line says the raw files were not re-verified.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pyarrow as pa

from shunkan.data import fo_bhav, fo_iv, fo_store
from shunkan.markets import Instrument, rules

INDIA = ("NSE", "NFO")
US = ("US",)


class NoOptionData(ValueError):
    pass


def market_of(inst: Instrument) -> str | None:
    if inst.market in INDIA:
        return "india"
    if inst.market in US:
        return "us"
    return None


def fo_symbol(inst: Instrument) -> str:
    return inst.code.upper()


def _manifest_days(root=None) -> list[date]:
    m = fo_iv._manifest(fo_store._root(root))
    return sorted({date.fromisoformat(d) for e in m.values() for d in e["days"]})


def sessions(start=None, end=None, root=None) -> list[date]:
    """Sessions with option rows: raw zips on disk, else the IV manifest's days."""
    raw = fo_bhav.sessions(start, end, root)
    if raw:
        return raw
    lo = pd.Timestamp(start).date() if start is not None else date.min
    hi = pd.Timestamp(end).date() if end is not None else date.max
    return [d for d in _manifest_days(root) if lo <= d <= hi]


def _direct(days, symbols, root, typed: bool):
    root = fo_store._root(root)
    if typed:
        man, base = fo_store._manifest(root), fo_store.typed_dir(root)
        read_month, frame, kinds = fo_store._read_month, fo_store._frame, None
    else:
        man, base = fo_iv._manifest(root), fo_iv.iv_dir(root)
        read_month, frame, kinds = fo_iv._read_month, fo_iv._frame, None
    by: dict[str, list[date]] = {}
    for d in days:
        by.setdefault(f"{d:%Y-%m}", []).append(d)
    tabs, missing = [], []
    for key, ds in sorted(by.items()):
        ent = man.get(key)
        path = fo_store._month_file(base, key)
        if ent is None or ent.get("file") is None or fo_store._stat(path) != ent["file"]:
            missing.extend(ds)
            continue
        try:
            tabs.append(read_month(path, ds, symbols, kinds))
        except (OSError, pa.ArrowException):
            missing.extend(ds)
    if not tabs:
        return None, missing
    return frame(pa.concat_tables(tabs)), missing


def iv_rows(symbol: str, start=None, end=None, root=None, greeks: bool = True
            ) -> tuple[pd.DataFrame, dict]:
    """Traded option rows (fo_iv COLUMNS, + greeks) for one F&O symbol, and where they came from."""
    sym = symbol.upper()
    if fo_bhav.sessions(start, end, root):
        rows = fo_iv.load_range(start, end, [sym], None, root, greeks=greeks)
        return rows, {"source": "NSE F&O bhavcopy closes, IV panel (fo_iv)", "verified": True,
                      "missing_days": []}
    days = sessions(start, end, root)
    if not days:
        raise NoOptionData(f"no stored NSE option history for {sym} in that range; run "
                           "`shunkan fetch fo --since YYYY-MM-DD`")
    got, missing = _direct(days, [sym], root, typed=False)
    if got is None or got.empty:
        raise NoOptionData(f"no stored option rows for {sym} between {days[0]} and {days[-1]}")
    rows = fo_iv.with_greeks(got) if greeks else got
    return rows.reset_index(drop=True), {
        "source": "NSE F&O bhavcopy closes, stored IV panel (raw bhavcopies not on disk, "
                  "not re-verified)", "verified": False,
        "missing_days": [str(d) for d in missing]}


def typed_rows(symbol: str, days, root=None) -> pd.DataFrame | None:
    """Typed F&O rows (underlying, lot, futures) for the days, raw-verified when possible."""
    days = sorted(set(days))
    if not days:
        return None
    sym = [symbol.upper()]
    got, rest = fo_store.read(days, sym, None, root)
    if rest:
        more, _ = _direct(rest, sym, root, typed=True)
        got = more if got is None else (got if more is None else pd.concat([got, more]))
    return got


def underlying(symbol: str, days, root=None, history: pd.Series | None = None) -> dict:
    """day -> (price, source). Exchange's underlying close, else the index history close.
    Pass `history` for an index only: a stock's stored close is adjusted for corporate actions."""
    out: dict[pd.Timestamp, tuple[float, str]] = {}
    typed = typed_rows(symbol, days, root)
    if typed is not None and not typed.empty:
        u = typed.dropna(subset=["underlying"]).groupby("date")["underlying"].median()
        for d, v in u.items():
            if np.isfinite(v) and v > 0:
                out[pd.Timestamp(d).normalize()] = (float(v), "bhavcopy underlying close")
    if history is not None:
        for d in days:
            k = pd.Timestamp(d).normalize()
            if k not in out and k in history.index and np.isfinite(history.loc[k]):
                out[k] = (float(history.loc[k]), "index close (history store)")
    return out


def history_close(symbol: str) -> pd.Series | None:
    """The stored daily close of the underlying, by date, or None."""
    from shunkan.store import HistoryArchive

    try:
        df = HistoryArchive().read(symbol)
    except Exception:
        return None
    if df is None or df.empty or "close" not in df:
        return None
    idx = pd.to_datetime(df["date"] if "date" in df else df.index)
    s = pd.Series(df["close"].to_numpy(dtype=float), index=pd.DatetimeIndex(idx).normalize())
    return s[~s.index.duplicated(keep="last")].sort_index()


OPTION_KINDS = ("OPTIDX", "OPTSTK")


def contract_lots(symbol: str, days, root=None, typed: pd.DataFrame | None = None
                  ) -> dict[tuple[pd.Timestamp, pd.Timestamp], int]:
    """(day, expiry) -> the lot the bhavcopy names for that day's option contracts of that
    expiry. A lot change applies to new contracts only, so the trade date's rule is not it."""
    t = typed if typed is not None else typed_rows(symbol, days, root)
    if t is None or t.empty or "lot" not in t:
        return {}
    keep = t["lot"].notna() & (t["lot"] > 0)
    if "kind" in t:
        keep &= t["kind"].isin(OPTION_KINDS)
    t = t[keep]
    if t.empty:
        return {}
    g = t.groupby([t["date"].dt.normalize(), t["expiry"].dt.normalize()])["lot"]
    return {(d, e): int(s.mode().iloc[0]) for (d, e), s in g}


def lot_on(symbol: str, day, market: str = "NSE", typed: pd.DataFrame | None = None,
           expiry=None) -> tuple[int | None, str]:
    """The contract's own lot from the bhavcopy, else the lot rule in force on `day`."""
    if typed is not None and not typed.empty and "lot" in typed:
        sel = typed[typed["kind"].isin(OPTION_KINDS)] if "kind" in typed else typed
        if expiry is not None:
            sel = sel[sel["expiry"].dt.normalize() == pd.Timestamp(expiry).normalize()]
        lots = sel["lot"].dropna()
        if len(lots):
            return int(lots.mode().iloc[0]), "bhavcopy contract lot"
    return rule_lot(symbol, day, market)


def rule_lot(symbol: str, day, market: str = "NSE") -> tuple[int | None, str]:
    r = rules.current(market, f"lot:{symbol.upper()}", day)
    if r is not None and r.get("lot"):
        return int(r["lot"]), (f"lot rule {r['id']} in force on the trade date "
                               f"{pd.Timestamp(day).date()} (the bhavcopy names no lot; a contract "
                               "listed before a lot change can carry the previous lot)")
    return None, "no lot size: neither the bhavcopy nor the rules name one"
