"""What a Lab trade costs, by market and by trade date.

The Lab charged 5 + 5 bps a side everywhere. That is right nowhere: an NSE
index future paid 0.01% STT on the sell side in 2022 and 0.05% from April
2026, a US ETF pays the SEC's Section 31 fee on sales at whatever rate was in
force on the settlement date, and a delivery trade in an Indian stock pays
0.1% STT on both sides. The "market" preset charges each fill from the dated
rules registry (markets/rules) on its own trade date; "flat" keeps the old
5 + 5 bps so earlier results can be reproduced exactly.

Every charge is a fraction of the traded notional, per side. Fees that are a
fixed amount per order (brokerage, a US commission) or per share (FINRA TAF)
are turned into a fraction at the configured capital, the Lab's starting
cash, as if the whole capital traded; lot rounding is not modelled. A day
before the registry's first row of a series is charged at that first row and
the cost table says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date

import numpy as np
import pandas as pd

from shunkan.markets import Instrument
from shunkan.markets import rules

PRESETS = ("market", "flat")
DEFAULT_PRESET = "market"
CAPITAL = 1_000_000.0
SLIPPAGE_BPS = 5.0
STATED_BPS = 10.0
INDIA = ("NSE", "BSE", "NFO", "BFO")
FLAT_NAME = "flat: 5 bps commission + 5 bps slippage a side (the Lab's earlier assumption)"


@dataclass(frozen=True)
class Charges:
    """Per-date cost fractions of one series: buy and sell side of a fill on
    that date, and the cost of rolling a held position at that date's close."""
    buy: np.ndarray
    sell: np.ndarray
    roll: np.ndarray | None = None

    def scaled(self, m: float) -> Charges:
        return Charges(self.buy * m, self.sell * m, None if self.roll is None else self.roll * m)

    def cut(self, a: int, b: int) -> Charges:
        return Charges(self.buy[a:b], self.sell[a:b], None if self.roll is None else self.roll[a:b])

    def at_bars(self) -> tuple[np.ndarray, np.ndarray]:
        """Buy and sell fractions aligned to the bar each is charged on: the
        engine charges a fill at bar t-1's close on bar t."""
        return _lag(self.buy), _lag(self.sell)


def _lag(x: np.ndarray) -> np.ndarray:
    return np.concatenate([x[:1], x[:-1]]) if len(x) else x


@dataclass
class CostModel:
    """One instrument's cost table. `charges(index, close)` gives the per-date
    fractions; `table(index, close)` the periods and what they are made of."""
    preset: str
    name: str
    market: str | None
    currency: str | None
    settings: dict = field(default_factory=dict)
    kind: str = "flat"
    symbol: str | None = None
    notes: list = field(default_factory=list)
    scale: float = 1.0
    rolls: frozenset = frozenset()

    def scaled(self, m: float) -> CostModel:
        return replace(self, scale=self.scale * m)

    def rolling(self, dates) -> CostModel:
        """The same table on a continuous future that rolls at these closes."""
        return replace(self, rolls=frozenset(pd.Timestamp(d) for d in dates))

    def mean_side_bps(self, index, close=None) -> float:
        ch = self.charges(index, close)
        if ch is None:
            return 10.0 * self.scale
        return float((ch.buy.mean() + ch.sell.mean()) / 2.0 * 1e4) if len(ch.buy) else 0.0

    @property
    def flat(self) -> bool:
        return self.kind == "flat"

    def parts(self, index: pd.DatetimeIndex, close: np.ndarray) -> dict[str, tuple[np.ndarray, np.ndarray]]:
        """Each component as (buy, sell) fractions per date."""
        n = len(index)
        if self.kind == "flat":
            c = np.full(n, 0.0005)
            return {"commission": (c, c), "slippage": (c, c)}
        if self.kind == "stated":
            c = np.full(n, self.settings["bps"] / 1e4)
            return {"stated": (c, c)}
        if self.kind == "us":
            return _us_parts(index, close, self.settings)
        return _india_parts(index, self.kind, self.symbol, self.settings)

    def charges(self, index, close=None) -> Charges | None:
        """None for the flat preset on a series that never rolls: the engine
        then charges exactly as it always has."""
        if self.flat and not self.rolls and self.scale == 1.0:
            return None
        idx = pd.DatetimeIndex(index)
        px = np.ones(len(idx)) if close is None else np.asarray(close, dtype=float)
        parts = self.parts(idx, px)
        buy = np.asarray(np.sum([b for b, _ in parts.values()], axis=0), dtype=float) * self.scale
        sell = np.asarray(np.sum([s for _, s in parts.values()], axis=0), dtype=float) * self.scale
        ch = Charges(buy, sell)
        return with_rolls(ch, idx.isin(list(self.rolls))) if self.rolls else ch

    def table(self, index, close=None) -> dict:
        """The cost table a result names: preset, settings, and each period in
        which the per-side charge was constant, in bps, with its parts and the
        registry rows behind it."""
        idx = pd.DatetimeIndex(index)
        out = {"preset": self.preset, "name": self.name, "market": self.market,
               "currency": self.currency, "settings": self.settings, "notes": list(self.notes),
               "periods": []}
        if not len(idx):
            return out
        px = np.ones(len(idx)) if close is None else np.asarray(close, dtype=float)
        parts = self.parts(idx, px)
        fixed = {k: v for k, v in parts.items() if k != "taf"}
        sig = np.round(np.column_stack([np.column_stack(v) for v in fixed.values()]), 12)
        rows = self._rows()
        starts = {int(idx.searchsorted(pd.Timestamp(r["effective_from"])))
                  for r in (rules.first(self.market, k) for k in rows) if r is not None}
        cuts = sorted({0, len(idx), *(i for i in starts if 0 < i < len(idx)),
                       *(i for i in range(1, len(idx)) if (sig[i] != sig[i - 1]).any())})
        for a, b in zip(cuts, cuts[1:]):
            lo, hi = idx[a], idx[b - 1]
            p = {"from": str(lo.date()), "to": str(hi.date()), "days": b - a,
                 "buy_bps": 0.0, "sell_bps": 0.0, "parts": {}}
            for k, (bu, se) in parts.items():
                vb, vs = float(np.median(bu[a:b])) * 1e4, float(np.median(se[a:b])) * 1e4
                p["parts"][k] = {"buy_bps": vb, "sell_bps": vs}
                p["buy_bps"] += vb
                p["sell_bps"] += vs
            p["rows"] = sorted({r["id"] for key in rows for r in [rules.current(self.market, key, lo)]
                                if r is not None})
            first = [rules.first(self.market, key) for key in rows]
            p["unsourced"] = [k for k, r in zip(rows, first) if r is not None
                              and lo.date() < date.fromisoformat(r["effective_from"])]
            out["periods"].append(p)
        return out

    def _rows(self) -> list[str]:
        k = self.kind
        if k == "india_futures":
            return ["stt:index_futures", "txn:index_futures", "ipft:index_futures",
                    "stamp:index_futures", "sebi_fee", "gst"] + \
                   ([f"txn:waiver:{self.symbol}"] if self.symbol else [])
        if k in ("india_delivery", "india_intraday"):
            mode = k.split("_")[1]
            return [f"stt:equity_{mode}", "txn:equity", "ipft:equity", f"stamp:equity_{mode}",
                    "sebi_fee", "gst"]
        if k == "us":
            return ["sec31", "taf:equity", "settlement:US"]
        return []


def _series(key: str, index: pd.DatetimeIndex, field_: str = "rate", market: str = "NSE",
            dates=None) -> np.ndarray:
    """A series' value on each date (or on `dates` when given, e.g. charge
    dates), the first row's before the registry starts, 0 where the series
    has lapsed (a waiver that ended)."""
    days = pd.DatetimeIndex(index if dates is None else dates)
    rows = [r for r in rules._series(rules.registry(market)).get(key, [])
            if "not implemented" not in r["flags"]]
    out = np.full(len(days), np.nan)
    if not rows:
        return out
    first = rows[0]
    bounds = sorted({pd.Timestamp(r["effective_from"]) for r in rows}
                    | {pd.Timestamp(r["until"]) + pd.Timedelta(days=1) for r in rows if r.get("until")})
    vals = []
    for b in bounds:
        r = rules.current(market, key, b)
        vals.append(np.nan if r is None or r.get(field_) is None else float(r[field_]))
    pos = np.searchsorted(np.array(bounds, dtype="datetime64[ns]"), days.values, side="right") - 1
    ok = pos >= 0
    out[ok] = np.array(vals)[pos[ok]]
    out[~ok] = float(first[field_]) if first.get(field_) is not None else np.nan
    return out


def _india_parts(index, kind, symbol, s) -> dict:
    n = len(index)
    z = np.zeros(n)
    brok = np.full(n, s["brokerage"] / s["capital"])
    slip = np.full(n, s["slippage_bps"] / 1e4)
    sebi = _series("sebi_fee", index)
    if kind == "india_futures":
        stt, stamp = _series("stt:index_futures", index), _series("stamp:index_futures", index)
        txn, ipft = _series("txn:index_futures", index), _series("ipft:index_futures", index)
        if symbol:
            w = _series(f"txn:waiver:{symbol}", index)
            txn = np.where(np.isnan(w), txn, w)
        parts = {"stt": (z, stt), "stamp": (stamp, z)}
    else:
        mode = kind.split("_")[1]
        stt = _series(f"stt:equity_{mode}", index)
        txn, ipft = _series("txn:equity", index), _series("ipft:equity", index)
        parts = {"stt": (stt if mode == "delivery" else z, stt),
                 "stamp": (_series(f"stamp:equity_{mode}", index), z)}
    gst = _series("gst", index) * (txn + ipft + sebi + brok)
    parts |= {"exchange": (txn, txn), "ipft": (ipft, ipft), "sebi": (sebi, sebi),
              "gst": (gst, gst), "brokerage": (brok, brok), "slippage": (slip, slip)}
    return {k: (np.nan_to_num(b), np.nan_to_num(v)) for k, (b, v) in parts.items()}


def _nyse_holidays(lo: int, hi: int) -> np.ndarray:
    return np.array(sorted(d for y in range(lo, hi + 1) for d in rules.nyse_holidays(y)),
                    dtype="datetime64[D]")


def charge_dates(index) -> pd.DatetimeIndex:
    """Section 31 charge date of a sale on each trade date: its settlement
    date, T+2 business days before 28-May-2024 and T+1 from then (Rule
    15c6-1, the settlement rows), on the NYSE calendar."""
    idx = pd.DatetimeIndex(index)
    if not len(idx):
        return idx
    k = _series("settlement:US", idx, "settle_days", "US").astype(int)
    days = idx.values.astype("datetime64[D]")
    hol = _nyse_holidays(idx[0].year, idx[-1].year + 1)
    out = np.busday_offset(days, k, roll="forward", holidays=hol)
    return pd.DatetimeIndex(out.astype("datetime64[ns]"))


def _us_parts(index, close, s) -> dict:
    n = len(index)
    z = np.zeros(n)
    sec = _series("sec31", index, market="US", dates=charge_dates(index))
    rate = _series("taf:equity", index, market="US")
    cap = _series("taf:equity", index, "cap", "US")
    price = np.where(np.asarray(close) > 0, np.asarray(close), np.nan)
    taf = np.nan_to_num(np.minimum(rate / price, cap / s["capital"]))
    comm = np.full(n, s["commission"] / s["capital"])
    slip = np.full(n, s["slippage_bps"] / 1e4)
    return {"sec31": (z, np.nan_to_num(sec)), "taf": (z, taf), "commission": (comm, comm),
            "slippage": (slip, slip)}


def model_for(inst: Instrument, preset: str = DEFAULT_PRESET, settings: dict | None = None) -> CostModel:
    """The cost table for an instrument. India index -> its tradable future's
    dated charges; India stock -> delivery (default) or intraday equity
    charges; US stock, ETF or index -> SEC Section 31 + FINRA TAF + a
    commission + slippage; anything else -> a stated bps a side."""
    if preset not in PRESETS:
        raise ValueError(f"cost preset {preset!r}: one of {', '.join(PRESETS)}")
    cfg = dict(settings or {})
    ccy = inst.currency
    if preset == "flat":
        return CostModel("flat", FLAT_NAME, None, ccy, {"commission_bps": 5.0, "slippage_bps": 5.0})
    base = {"capital": float(cfg.get("capital", CAPITAL)),
            "slippage_bps": float(cfg.get("slippage_bps", SLIPPAGE_BPS))}
    if inst.market in INDIA and inst.kind in ("index", "future"):
        fut = inst.tradable if inst.kind == "index" else inst.id
        sym = (fut or inst.id).split(":", 1)[1]
        notes = ["exchange charge: NSE's first slab until Sep-2024, flat from Oct-2024",
                 "brokerage per order at the capital: Rs 20 a side by default",
                 "GST 18% on brokerage, exchange charge, IPFT and SEBI fee"]
        if inst.kind == "index" and not inst.tradable:
            notes.append(f"{inst.id} has no listed future; NSE index futures charges stand in")
        if inst.market in ("BSE", "BFO"):
            notes.append("BSE futures charges are not in the registry; NSE's are charged")
        s = {**base, "brokerage": float(cfg.get("brokerage", 20.0))}
        name = f"India index futures ({fut or inst.id}): dated STT, exchange, IPFT, stamp, SEBI, GST"
        return CostModel("market", name, "NSE", ccy, s, "india_futures", sym, notes)
    if inst.market in INDIA:
        mode = cfg.get("equity", "delivery")
        if mode not in ("delivery", "intraday"):
            raise ValueError("equity costs: 'delivery' or 'intraday'")
        s = {**base, "brokerage": float(cfg.get("brokerage", 0.0 if mode == "delivery" else 20.0)),
             "equity": mode}
        notes = [f"equity {mode} rates" + ("" if mode == "delivery" else
                 ": only right when every position closes the same day"),
                 "the stamp rates are not primary-checked (registry rows flagged unverified)"]
        name = f"India equity {mode}: dated STT, NSE charge, IPFT, stamp, SEBI, GST"
        return CostModel("market", name, "NSE", ccy, s, f"india_{mode}", None, notes)
    if inst.market == "US":
        s = {**base, "commission": float(cfg.get("commission", 0.0))}
        notes = ["SEC Section 31 on sales at the rate of the charge (settlement) date",
                 "FINRA TAF per share sold on the series' own price, capped per trade at the capital"]
        if inst.kind == "index":
            notes.append(f"index: charged as its ETF ({inst.tradable}); per-share fees use the "
                         "index level, so TAF is understated (it is under 0.01 bps either way)")
        name = "US equities: SEC Section 31 + FINRA TAF + commission + slippage"
        return CostModel("market", name, "US", ccy, s, "us", None, notes)
    bps = float(cfg.get("bps", STATED_BPS))
    return CostModel("market", f"stated: {bps:g} bps a side (no dated rules for {inst.market})",
                     None, ccy, {"bps": bps}, "stated", None,
                     ["no rules registry for this market; the bps setting is the whole cost"])


def with_rolls(ch: Charges, rolled: np.ndarray) -> Charges:
    """Charges plus a roll on each flagged date: a sell of the old contract and
    a buy of the new, at that date's rates."""
    return replace(ch, roll=np.where(rolled, ch.buy + ch.sell, 0.0))


def day_rates(model: CostModel, day, price: float = 1.0) -> dict:
    """The buy and sell charge, in bps, for one fill on `day` (for reports)."""
    idx = pd.DatetimeIndex([pd.Timestamp(day)])
    parts = model.parts(idx, np.array([price]))
    return {"buy_bps": sum(float(b[0]) for b, _ in parts.values()) * 1e4,
            "sell_bps": sum(float(s[0]) for _, s in parts.values()) * 1e4,
            "parts": {k: (float(b[0]) * 1e4, float(s[0]) * 1e4) for k, (b, s) in parts.items()}}

