"""What a fill at an end-of-day close really costs: a half-spread, measured when the store can.

The bhavcopy close is a last trade, not a price anyone could deal at. A fill here is the close
minus a half-spread when selling and plus one when buying. The half-spread for a day and premium
bucket comes, in order, from:

  1. stored chain snapshots of that day that kept a bid/ask mid: |last - mid| per strike. The last
     trade hit one side of the book, so its distance from the mid estimates half the spread;
  2. 1-minute option bars of that day: Roll's estimator, sqrt(-cov) of successive close changes,
     where the covariance is negative (bid-ask bounce);
  3. otherwise the assumed model: a fraction of premium by bucket, labelled "assumed spread".

Measured values are fractions of premium, medians per bucket, so a measurement on one strike
prices another strike of the same premium size.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

BUCKETS = (0.0, 10.0, 50.0, 200.0, float("inf"))
ASSUMED = {"fractions": [0.025, 0.01, 0.005, 0.003], "min_points": 0.0}
MIN_MINUTES = 30
MIN_STRIKES = 3


def _store() -> Path:
    from shunkan.store.store import STORE_DIR

    return STORE_DIR


def bucket(premium: float) -> int:
    for i in range(len(BUCKETS) - 1):
        if BUCKETS[i] <= premium < BUCKETS[i + 1]:
            return i
    return len(BUCKETS) - 2


def _medians(frac: np.ndarray, prem: np.ndarray) -> dict[int, float]:
    out = {}
    ok = np.isfinite(frac) & np.isfinite(prem) & (prem > 0) & (frac >= 0)
    frac, prem = frac[ok], prem[ok]
    b = np.array([bucket(p) for p in prem], dtype=int)
    for i in np.unique(b):
        sel = frac[b == i]
        if len(sel) >= MIN_STRIKES:
            out[int(i)] = float(np.median(sel))
    return out


def from_snapshot(path: Path) -> dict[int, float]:
    try:
        f = pd.read_parquet(path)
    except Exception:
        return {}
    fr, pr = [], []
    for side in ("call", "put"):
        if f"{side}_mid" not in f:
            continue
        mid = pd.to_numeric(f[f"{side}_mid"], errors="coerce").to_numpy(float)
        ltp = pd.to_numeric(f[f"{side}_ltp"], errors="coerce").to_numpy(float)
        with np.errstate(invalid="ignore", divide="ignore"):
            fr.append(np.abs(ltp - mid) / mid)
        pr.append(mid)
    if not fr:
        return {}
    return _medians(np.concatenate(fr), np.concatenate(pr))


def roll(closes: np.ndarray) -> float:
    """Roll (1984) half-spread from successive price changes; NaN without bid-ask bounce."""
    d = np.diff(np.asarray(closes, float))
    d = d[np.isfinite(d)]
    if len(d) < MIN_MINUTES:
        return float("nan")
    c = np.cov(d[1:], d[:-1])[0, 1]
    return float(np.sqrt(-c)) if c < 0 else float("nan")


def from_minutes(path: Path) -> dict[int, float]:
    """roll() per contract, vectorised: one day is about a thousand contracts."""
    try:
        f = pd.read_parquet(path, columns=["time", "expiry", "strike", "right", "close"])
    except Exception:
        return {}
    if f.empty:
        return {}
    f = f.sort_values(["expiry", "strike", "right", "time"], kind="stable")
    gid = f.groupby(["expiry", "strike", "right"], sort=False).ngroup().to_numpy()
    c = f["close"].to_numpy(float)
    same = np.r_[False, gid[1:] == gid[:-1]]
    d = np.where(same, np.r_[np.nan, np.diff(c)], np.nan)
    prev = np.where(np.r_[False, gid[1:] == gid[:-1]], np.r_[np.nan, d[:-1]], np.nan)
    ok = np.isfinite(d) & np.isfinite(prev)
    g = pd.DataFrame({"g": gid[ok], "x": d[ok], "y": prev[ok], "xy": d[ok] * prev[ok]})
    s = g.groupby("g").agg(n=("x", "size"), sx=("x", "sum"), sy=("y", "sum"), sxy=("xy", "sum"))
    s = s[s["n"] >= MIN_MINUTES - 1]
    cov = (s["sxy"] - s["sx"] * s["sy"] / s["n"]) / (s["n"] - 1)
    last = pd.Series(c).groupby(gid).last()
    lp = last.reindex(s.index).to_numpy(float)
    h = np.sqrt(np.where(cov.to_numpy() < 0, -cov.to_numpy(), np.nan))
    keep = np.isfinite(h) & (lp > 0)
    return _medians(h[keep] / lp[keep], lp[keep])


def measured(symbol: str, day: str, store: str | None = None) -> tuple[dict[int, float], str | None]:
    base = Path(store) if store else _store()
    sym = symbol.upper()
    snap = base / "chains" / sym / f"{day}.parquet"
    if snap.exists():
        m = from_snapshot(snap)
        if m:
            return m, "measured: |last - mid| in the stored chain snapshot"
    mins = base / "ext" / "clean" / "opt_1m" / sym / f"{day}.parquet"
    if mins.exists():
        m = from_minutes(mins)
        if m:
            return m, "measured: Roll estimate from 1-minute option closes"
    return {}, None


class SpreadModel:
    """Half-spread in points for a premium on a day; every answer names where it came from."""

    def __init__(self, symbol: str, assumed: dict | None = None, measure: bool = True,
                 store: Path | None = None, cache: Path | None = None):
        a = {**ASSUMED, **(assumed or {})}
        fr = [float(x) for x in a["fractions"]]
        if len(fr) != len(BUCKETS) - 1 or any(not (0 <= x < 0.5) for x in fr):
            raise ValueError(f"assumed spread needs {len(BUCKETS) - 1} fractions in [0, 0.5)")
        self.symbol, self.fractions, self.min_points = symbol.upper(), fr, float(a["min_points"])
        self.measure, self.store = measure, (str(store) if store else None)
        self.used: dict[str, int] = {}
        self.cache, self._seen, self._dirty = cache, {}, False
        if cache is not None:
            try:
                raw = json.loads(Path(cache).read_text(encoding="utf-8"))
                self._seen = {d: ({int(k): float(v) for k, v in m.items()}, src)
                              for d, (m, src) in raw.get(self.symbol, {}).items()}
            except (OSError, ValueError, AttributeError, TypeError):
                self._seen = {}

    def _day(self, key: str) -> tuple[dict[int, float], str | None]:
        if key not in self._seen:
            self._seen[key] = measured(self.symbol, key, self.store)
            self._dirty = True
        return self._seen[key]

    def save(self) -> None:
        """Measuring a day reads a minute file; keep the answer so the next run does not."""
        if self.cache is None or not self._dirty:
            return
        p = Path(self.cache)
        try:
            raw = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except (OSError, ValueError):
            raw = {}
        raw[self.symbol] = {d: [{str(k): v for k, v in m.items()}, src] for d, (m, src) in self._seen.items()}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw), encoding="utf-8")
        tmp.replace(p)
        self._dirty = False

    def describe(self) -> dict:
        edges = [f"{BUCKETS[i]:g}-{BUCKETS[i + 1]:g}" for i in range(len(BUCKETS) - 1)]
        return {"buckets_premium": edges, "assumed_half_spread_fraction": self.fractions,
                "assumed_min_points": self.min_points, "measure": self.measure,
                "used": dict(self.used)}

    def half(self, premium: float, day) -> tuple[float, str]:
        if not (premium > 0):
            return 0.0, "no premium"
        key = str(pd.Timestamp(day).date())
        b = bucket(premium)
        if self.measure:
            m, src = self._day(key)
            if b in m:
                self.used[src] = self.used.get(src, 0) + 1
                return max(m[b] * premium, self.min_points), src
        lab = "assumed spread"
        self.used[lab] = self.used.get(lab, 0) + 1
        return max(self.fractions[b] * premium, self.min_points), lab
