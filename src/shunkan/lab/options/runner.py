"""Run a written-down option strategy over stored end-of-day history and score it like a Lab run.

One position at a time. Each trade opens at entry-day closes, is marked at every later close
(a leg that did not trade keeps its last close, and the mark is counted stale; exits are only
taken on a full mark), leaves on the first of stop, take-profit or the DTE time exit, else is
settled at intrinsic on the underlying's close at expiry; a leg that outlives that expiry (a
calendar's far leg) closes at its first print from then on, else settles at its own expiry, and
is never closed at a carried-forward close. Two P&Ls: fills at the close, and
fills at the close minus a half-spread when selling and plus one when buying (fills.py). Charges
are the dated NSE F&O schedule on every fill's own day (backtest/costs.py), exercise STT on
in-the-money longs at settlement.

Capital: no historical margin model exists in the repo, so a debit structure is charged its
premium at risk, a defined-risk credit structure its stated max loss (widest wing less the
credit), and an undefined-risk short an assumed share of the underlying's notional, labelled.
Daily returns are daily P&L over the open trade's capital; flat days return zero.

The gate is the Lab's: deflated Sharpe of the spread-basis daily returns after the split at the
instrument's trial count (equity, option and intraday runs share one ledger bucket per
instrument id), and a timing test. The timing test for an option rule is random entry: the same
structure, same days-to-expiry target and exits, opened on random sessions of the test period
(the weekday filter dropped). A rule with nothing but a calendar in it cannot beat that pool,
and fails, as the equity Lab fails a buy-and-hold.
"""

from __future__ import annotations

import itertools
import json
import math
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from shunkan._lock import exclusive
from shunkan.backtest import costs
from shunkan.backtest import robustness as rb
from shunkan.backtest.options import nearest_traded, strike_by_delta
from shunkan.backtest.trials import TrialLedger, fingerprint
from shunkan.backtest.validate import (PermutationResult, SearchTrials, Validation,
                                       deflated_sharpe, sharpe)
from shunkan.lab.options import data, fills, models
from shunkan.markets import Instrument, instrument_ids, legacy_name, resolve

DEFAULT_SPLIT = "2023-01-01"
N_PERM = 1000
MIN_TRADES = 5
MAX_GRID = 64
FAMILY = "options"
KIND = "lab-options"


def clean(x):
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(x) else None
    if isinstance(x, pd.Timestamp):
        return str(x.date())
    return x


class Book:
    """Every traded option of one symbol: (day, expiry, strike, right) -> (close, contracts, delta)."""

    def __init__(self, rows: pd.DataFrame):
        r = rows[rows["right"].isin(("CE", "PE"))]
        day = r["date"].dt.normalize()
        exp = r["expiry"].dt.normalize()
        k = r["strike"].astype(float)
        delta = r["delta"].to_numpy(float) if "delta" in r else np.full(len(r), np.nan)
        self.q = dict(zip(zip(day, exp, k, r["right"]),
                          zip(r["close"].to_numpy(float), r["contracts"].to_numpy(int), delta)))
        g = pd.DataFrame({"d": day, "e": exp, "k": k, "f": r["forward"].to_numpy(float)})
        self.strikes = {key: np.unique(v.to_numpy()) for key, v in g.groupby(["d", "e"])["k"]}
        self.fwd = g.groupby(["d", "e"])["f"].first().to_dict()
        self.expiries: dict[pd.Timestamp, list[pd.Timestamp]] = {}
        for d, e in self.strikes:
            self.expiries.setdefault(d, []).append(e)
        for v in self.expiries.values():
            v.sort()
        self.days = sorted(self.expiries)

    def traded(self, day, expiry, strike, right) -> tuple[float, int, float] | None:
        q = self.q.get((day, expiry, float(strike), right))
        return q if q is not None and q[1] > 0 and math.isfinite(q[0]) and q[0] > 0 else None


class View:
    """One expiry of a Book behind backtest.options' DailyChain interface."""

    def __init__(self, book: Book, expiry: pd.Timestamp):
        self.b, self.e = book, expiry

    def quote(self, day, strike, right):
        q = self.b.q.get((day, self.e, float(strike), right))
        return None if q is None else (q[0], q[1])

    def traded(self, day, strike, right) -> bool:
        return self.b.traded(day, self.e, strike, right) is not None

    def strikes(self, day):
        return self.b.strikes.get((day, self.e), np.empty(0))

    def delta(self, day, strike, right):
        q = self.b.q.get((day, self.e, float(strike), right))
        return math.nan if q is None else q[2]


@dataclass
class Trade:
    entry: pd.Timestamp
    exit: pd.Timestamp
    kind: str
    legs: list
    expiry: pd.Timestamp
    lot: int
    lot_source: str
    capital: float
    capital_basis: str
    premium: float                     # |entry value| per unit at the close
    pnl_close: float                   # currency per lot, net of charges
    pnl_spread: float
    charges_close: float
    charges_spread: float
    days: dict = field(default_factory=dict)   # day -> (pnl_close, pnl_spread)
    stale_marks: int = 0
    settle_source: str | None = None
    notes: list = field(default_factory=list)
    fills: dict = field(default_factory=dict)  # spread source -> fills of this trade

    @property
    def ret(self) -> float:
        return self.pnl_spread / self.capital

    def row(self) -> dict:
        return {"entry": str(self.entry.date()), "exit": str(self.exit.date()), "exit_kind": self.kind,
                "expiry": str(self.expiry.date()),
                "legs": [{"expiry": str(e.date()), "right": r, "strike": k, "qty": q}
                         for e, r, k, q in self.legs],
                "lot": self.lot, "capital": self.capital, "capital_basis": self.capital_basis,
                "premium": self.premium, "pnl_close": self.pnl_close, "pnl_spread": self.pnl_spread,
                "charges_spread": self.charges_spread, "return_spread": self.ret,
                "stale_marks": self.stale_marks, "settle_source": self.settle_source}


def _india_charge(day: pd.Timestamp, legs: list[tuple[str, float, int]], exercised, notes: set) -> float:
    on = day.date()
    if on < costs.SOURCED_FROM:
        notes.add(f"days before {costs.SOURCED_FROM} charged at the earliest sourced schedule (assumed)")
        on = costs.SOURCED_FROM
    total = costs.cost_of([costs.Fill(s, p, u) for s, p, u in legs], on=on, strict=True).total if legs else 0.0
    if exercised:
        stt = costs.schedule_on(on, strict=True).stt_exercise_intrinsic
        total += sum(stt * v * u for v, u in exercised)
    return total


CHARGES = {"india": (_india_charge, "NSE F&O dated charges on each fill's day (backtest/costs.py)")}


class Engine:
    """One symbol's stored history, ready to simulate any spec on."""

    def __init__(self, inst: Instrument, root=None, spread_cache: Path | None = None,
                 rows: pd.DataFrame | None = None, settle: dict | None = None):
        """`rows` and `settle` (day -> (price, source)) replace the store, for a synthetic history."""
        self.inst = inst
        self.market = data.market_of(inst)
        if self.market not in CHARGES:
            raise data.NoOptionData(
                f"no stored option history for {inst.label()} ({inst.market}): a strategy test needs "
                "end-of-day option closes, which this app stores for NSE F&O only")
        self.charge, self.charge_name = CHARGES[self.market]
        self.sym = data.fo_symbol(inst)
        self.root = root
        self.supplied = rows is not None
        if rows is None:
            rows, self.src = data.iv_rows(self.sym, None, None, root, greeks=True)
        else:
            self.src = {"source": "caller-supplied rows", "verified": False}
        self.book = Book(rows)
        self.index = pd.DatetimeIndex(self.book.days)
        self._lots: dict[str, dict] = {}
        if self.supplied:
            self._lots[""] = data.contract_lots(self.sym, None, typed=rows) if "lot" in rows else {}
        self.hist = None
        if settle is None:
            index_like = self.market == "india" and inst.kind == "index"
            self.hist = data.history_close(inst.code) if index_like else None
            exp_days = sorted({e for v in self.book.expiries.values() for e in v})
            settle = data.underlying(self.sym, [e.date() for e in exp_days], root, self.hist)
        self.settle = {pd.Timestamp(k).normalize(): v for k, v in settle.items()}
        self.open_at_end = 0
        self.spread_cache = spread_cache
        self.notes: set[str] = set()

    # -- strikes ---------------------------------------------------------------------------------

    def _step(self, d, e) -> float:
        k = self.book.strikes.get((d, e), np.empty(0))
        diffs = np.diff(np.unique(k))
        return float(np.min(diffs[diffs > 0])) if len(diffs) and (diffs > 0).any() else 1.0

    def _atm(self, d, e, f, rights=("CE", "PE"), also=None) -> float | None:
        best = None
        for k in self.book.strikes.get((d, e), ()):
            if all(self.book.traded(d, e, k, r) for r in rights) and \
                    (also is None or self.book.traded(d, also, k, rights[0])):
                if best is None or abs(k - f) < abs(best - f):
                    best = float(k)
        return best

    def _otm(self, spec, d, e, f, right, delta, points) -> float | None:
        v = View(self.book, e)
        s = spec["strikes"]
        if s["by"] == "points":
            sgn = 1 if right == "CE" else -1
            return nearest_traded(v, d, f + sgn * points, right, self._step(d, e), sgn, 40)
        target = delta if right == "CE" else -delta
        return strike_by_delta(v, d, right, target, s["delta_tol"])

    def _wing(self, spec, d, e, f, right, short_k) -> float | None:
        s = spec["strikes"]
        v = View(self.book, e)
        sgn = 1 if right == "CE" else -1
        if s["wing_points"] is not None:
            return nearest_traded(v, d, short_k + sgn * s["wing_points"], right, self._step(d, e), sgn,
                                  40, beyond=short_k)
        k = strike_by_delta(v, d, right, sgn * s["wing_delta"], s["delta_tol"])
        return k if k is not None and sgn * (k - short_k) > 0 else None

    def legs(self, spec: dict, d: pd.Timestamp) -> tuple[list, pd.Timestamp] | None:
        e_ = spec["entry"]
        exps = [e for e in self.book.expiries.get(d, []) if (e - d).days >= 1]
        cand = [(abs((e - d).days - e_["dte"]), e) for e in exps if abs((e - d).days - e_["dte"]) <= e_["dte_tol"]]
        if not cand:
            return None
        e = min(cand)[1]
        f = self.book.fwd.get((d, e))
        if f is None or not np.isfinite(f):
            return None
        st, s = spec["structure"], spec["strikes"]
        sign = -1 if spec["side"] == "short" else 1
        if st == "straddle":
            k = self._atm(d, e, f)
            out = None if k is None else [(e, "CE", k, sign), (e, "PE", k, sign)]
        elif st in ("strangle", "iron_condor"):
            kc = self._otm(spec, d, e, f, "CE", s["delta"], s["points"])
            kp = self._otm(spec, d, e, f, "PE", s["delta"], s["points"])
            if kc is None or kp is None or kc <= kp:
                return None
            out = [(e, "CE", kc, sign), (e, "PE", kp, sign)]
            if st == "iron_condor":
                wc, wp = self._wing(spec, d, e, f, "CE", kc), self._wing(spec, d, e, f, "PE", kp)
                if wc is None or wp is None:
                    return None
                out += [(e, "CE", wc, -sign), (e, "PE", wp, -sign)]
        elif st == "vertical":
            r = s["right"]
            k = self._otm(spec, d, e, f, r, s["delta"], s["points"])
            w = None if k is None else self._wing(spec, d, e, f, r, k)
            out = None if w is None else [(e, r, k, sign), (e, r, w, -sign)]
        else:
            r = s["right"]
            far = [(abs((x - d).days - s["far_dte"]), x) for x in exps if x > e]
            if not far:
                return None
            x = min(far)[1]
            k = self._atm(d, e, f, (r,), also=x)
            out = None if k is None else [(e, r, k, -sign), (x, r, k, sign)]
        return (out, e) if out else None

    # -- one trade -------------------------------------------------------------------------------

    def _month_lots(self, d: pd.Timestamp) -> dict:
        if self.supplied:
            return self._lots[""]
        key = f"{d:%Y-%m}"
        if key not in self._lots:
            days = [x.date() for x in self.book.days if f"{x:%Y-%m}" == key]
            self._lots[key] = data.contract_lots(self.sym, days, self.root)
        return self._lots[key]

    def lot(self, d: pd.Timestamp, expiries) -> tuple[int | None, str]:
        """The legs' own contract lot from that day's bhavcopy, else the dated rule."""
        got = self._month_lots(d)
        known = {got[(d, e)] for e in expiries if (d, e) in got}
        if len(known) > 1:
            return None, ("legs carried different contract lots on the entry day; one lot a leg "
                          "would not be the structure, those entries dropped")
        if known:
            return known.pop(), "bhavcopy contract lot"
        lot, src = data.rule_lot(self.sym, d.date(), "NSE" if self.market == "india" else self.inst.market)
        if lot is not None:
            self.notes.add("lot from the dated rule on the trade date where the bhavcopy names none "
                           "(a contract listed before a lot change can carry the previous lot)")
        return lot, src

    def _settle(self, e: pd.Timestamp) -> tuple[float | None, str | None]:
        """The underlying's close on expiry day; a listed expiry that is not a session (a
        holiday moved it earlier) settles on the last session before it."""
        day, moved = e, ""
        if e not in self.book.expiries:
            j = self.index.searchsorted(e) - 1
            if j < 0:
                return None, None
            day, moved = self.index[j], f", settled {self.index[j].date()} (listed expiry not a session)"
            if day not in self.settle:
                hist = self.settle_extra(day)
                if hist is not None:
                    return hist[0], hist[1] + moved
        got = self.settle.get(day)
        if got is not None:
            return got[0], got[1] + moved
        f = self.book.fwd.get((day, e))
        if f is not None and np.isfinite(f):
            return float(f), "parity forward on the settlement day (no underlying close stored)" + moved
        return None, None

    def settle_extra(self, day: pd.Timestamp):
        got = data.underlying(self.sym, [day.date()], self.root, self.hist)
        self.settle.update(got)
        return got.get(day)

    def _close_rest(self, legs, units, rest, last, near, near_val, ex, prev, lot, days, spread, notes):
        """Legs that outlive the near expiry (a calendar's far leg) close at the first session
        from the near expiry on where every one of them traded, else they are held to their own
        expiry and settled there. A carried-forward close is never a fill."""
        side = lambda qty: "SELL" if qty > 0 else "BUY"  # noqa: E731
        fx = min(legs[j][0] for j in rest)
        i = self.index.searchsorted(near)
        if near not in self.index:
            i = max(i - 1, 0)
        cur, pre, late = list(last), 0.0, 0
        while i < len(self.index) and self.index[i] < fx:
            t = self.index[i]
            q = [self.book.traded(t, legs[j][0], legs[j][2], legs[j][1]) for j in rest]
            if all(c is not None for c in q):
                px = [c[0] for c in q]
                h = [spread.half(c, t)[0] for c in px]
                fp = [c - hh if legs[j][3] > 0 else c + hh for j, c, hh in zip(rest, px, h)]
                cc = self.charge(t, [(side(legs[j][3]), c, units[j]) for j, c in zip(rest, px)], [], notes)
                cs = self.charge(t, [(side(legs[j][3]), p, units[j]) for j, p in zip(rest, fp)], [], notes)
                xc = near_val + sum(legs[j][3] * c for j, c in zip(rest, px))
                xf = near_val + sum(legs[j][3] * p for j, p in zip(rest, fp))
                src = None
                if late:
                    src = f"far leg untraded on the near expiry, closed {t.date()} (first session it traded)"
                    self.notes.add("a far leg untraded on the near expiry is closed at the first later "
                                   "session it traded, else held to its own expiry")
                return t, xc, xf, ex + cc, ex + cs, prev, pre, late, src
            for j, c in zip(rest, q):
                if c is not None:
                    cur[j] = c[0]
            v = near_val + sum(legs[j][3] * cur[j] for j in rest)
            a, b = days.get(t, (0.0, 0.0))
            take = ex - pre
            days[t] = (a + (v - prev) * lot - take, b + (v - prev) * lot - take)
            pre, prev, late = ex, v, late + 1
            i += 1
        if fx > self.index[-1]:
            self.open_at_end += 1
            return None
        s2, src2 = self._settle(fx)
        if s2 is None:
            self.notes.add(f"no settlement price for expiry {fx.date()}; trades into it dropped")
            return None
        val, exercised = near_val, []
        for j in rest:
            e, r, k, qty = legs[j]
            v = max(s2 - k, 0.0) if r == "CE" else max(k - s2, 0.0)
            val += qty * v
            if qty > 0 and v > 0:
                exercised.append((v, units[j]))
        tot = ex + (self.charge(fx, [], exercised, notes) if exercised else 0.0)
        self.notes.add("a far leg untraded on the near expiry is closed at the first later session it "
                       "traded, else held to its own expiry")
        return (fx, val, val, tot, tot, prev, pre, late,
                f"far leg never traded after the near expiry, held and settled {fx.date()} ({src2})")

    def _capital(self, spec, legs, fill_value: float, f: float, lot: int) -> tuple[float, str]:
        st, side = spec["structure"], spec["side"]
        if st in ("iron_condor", "vertical") and side == "short":
            widths = []
            for r in ("CE", "PE"):
                ks = [k for _, rr, k, _ in legs if rr == r]
                if len(ks) == 2:
                    widths.append(abs(ks[0] - ks[1]))
            loss = max(widths) + fill_value
            if loss > 0:
                return loss * lot, "stated max loss: widest wing less the credit (defined risk)"
        if fill_value > 0 and side == "long":
            return fill_value * lot, "premium at risk (debit)"
        pct = spec["capital"]["assumed_margin_pct"]
        return pct / 100.0 * f * lot, (f"assumed: {pct:g}% of the underlying notional per lot "
                                       "(no historical margin model in this app)")

    def trade(self, spec: dict, d: pd.Timestamp, spread: fills.SpreadModel) -> Trade | None:
        got = self.legs(spec, d)
        if got is None:
            return None
        legs, near = got
        u0 = dict(spread.used)
        q0 = [self.book.traded(d, e, k, r) for e, r, k, _ in legs]
        if any(q is None for q in q0):
            return None
        lot, lot_src = self.lot(d, sorted({e for e, *_ in legs}))
        if lot is None:
            self.notes.add(lot_src)
            return None
        c0 = [q[0] for q in q0]
        h0 = [spread.half(c, d)[0] for c in c0]
        fill0 = [c + h if qty > 0 else max(c - h, 0.0) for c, h, (_, _, _, qty) in zip(c0, h0, legs)]
        v0 = sum(qty * c for c, (_, _, _, qty) in zip(c0, legs))
        f0 = sum(qty * p for p, (_, _, _, qty) in zip(fill0, legs))
        prem = abs(v0)
        if prem <= 0:
            return None
        units = [abs(qty) * lot for *_, qty in legs]
        side = lambda qty, opening: "BUY" if (qty > 0) == opening else "SELL"  # noqa: E731
        notes: set = set()
        cc = self.charge(d, [(side(l[3], True), c, u) for l, c, u in zip(legs, c0, units)], [], notes)
        cs = self.charge(d, [(side(l[3], True), p, u) for l, p, u in zip(legs, fill0, units)], [], notes)
        f = self.book.fwd[(d, near)]
        cap, cap_basis = self._capital(spec, legs, f0, f, lot)
        days = {d: (-cc, (v0 - f0) * lot - cs)}
        x = spec["exits"]
        tp, sl, xd = x["take_profit_pct"], x["stop_pct"], x["exit_dte"]
        last, prev, stale = list(c0), v0, 0
        kind, exit_day, settle_src, pre = "settle", near, None, 0.0
        i = self.index.searchsorted(d, side="right")
        exit_px = None
        while i < len(self.index) and self.index[i] < near:
            t = self.index[i]
            cur = [self.book.traded(t, e, k, r) for e, r, k, _ in legs]
            full = all(c is not None for c in cur)
            last = [c[0] if c is not None else p for c, p in zip(cur, last)]
            stale += 0 if full else 1
            v = sum(qty * c for c, (_, _, _, qty) in zip(last, legs))
            hit = None
            if full:
                pnl = v - v0
                if sl is not None and pnl <= -sl / 100.0 * prem:
                    hit = "stop"
                elif tp is not None and pnl >= tp / 100.0 * prem:
                    hit = "take"
                elif xd is not None and (near - t).days <= xd:
                    hit = "time"
            if hit:
                kind, exit_day, exit_px = hit, t, last
                break
            days[t] = ((v - prev) * lot, (v - prev) * lot)
            prev = v
            i += 1
        if exit_px is not None:
            h = [spread.half(c, exit_day)[0] for c in exit_px]
            xf = [c - hh if qty > 0 else c + hh for c, hh, (_, _, _, qty) in zip(exit_px, h, legs)]
            xc_val = sum(qty * c for c, (_, _, _, qty) in zip(exit_px, legs))
            xf_val = sum(qty * p for p, (_, _, _, qty) in zip(xf, legs))
            ec = self.charge(exit_day, [(side(l[3], False), c, u) for l, c, u in zip(legs, exit_px, units)], [], notes)
            es = self.charge(exit_day, [(side(l[3], False), p, u) for l, p, u in zip(legs, xf, units)], [], notes)
        else:
            if near > self.index[-1]:
                self.open_at_end += 1
                return None
            s, settle_src = self._settle(near)
            if s is None:
                self.notes.add(f"no settlement price for expiry {near.date()}; trades into it dropped")
                return None
            near_val, exercised, rest = 0.0, [], []
            for j, ((e, r, k, qty), u) in enumerate(zip(legs, units)):
                if e == near:
                    v = max(s - k, 0.0) if r == "CE" else max(k - s, 0.0)
                    near_val += qty * v
                    if qty > 0 and v > 0:
                        exercised.append((v, u))
                else:
                    rest.append(j)
            ex = self.charge(near, [], exercised, notes) if exercised else 0.0
            xc_val = xf_val = near_val
            ec = es = ex
            if rest:
                got = self._close_rest(legs, units, rest, last, near, near_val, ex, prev, lot, days,
                                       spread, notes)
                if got is None:
                    return None
                exit_day, xc_val, xf_val, ec, es, prev, pre, late, src2 = got
                stale += late
                if src2:
                    settle_src = f"{settle_src}; {src2}"
        day = exit_day
        if day not in self.index:
            j = min(self.index.searchsorted(day), len(self.index) - 1)
            day = self.index[j]
        later = self._month_lots(day)
        if any(later.get((day, e), lot) != lot for e in {e for e, *_ in legs}):
            self.notes.add("a contract's lot changed while the trade was open (a corporate action "
                           "adjusts strike and lot); those trades dropped")
            return None
        a, b = days.get(day, (0.0, 0.0))
        days[day] = (a + (xc_val - prev) * lot - (ec - pre), b + (xf_val - prev) * lot - (es - pre))
        self.notes |= notes
        pc = (xc_val - v0) * lot - cc - ec
        ps = (xf_val - f0) * lot - cs - es
        used = {k: n - u0.get(k, 0) for k, n in spread.used.items() if n - u0.get(k, 0)}
        return Trade(d, exit_day, kind, legs, near, lot, lot_src, cap, cap_basis, prem, pc, ps,
                     cc + ec, cs + es, days, stale, settle_src, fills=used)

    # -- a whole history -------------------------------------------------------------------------

    def spread_model(self, spec) -> fills.SpreadModel:
        sp = spec["spread"]
        assumed = {"min_points": sp["min_points"]}
        if sp["fractions"] is not None:
            assumed["fractions"] = sp["fractions"]
        return fills.SpreadModel(self.sym, assumed, sp["measure"], cache=self.spread_cache)

    def trades(self, spec: dict, spread: fills.SpreadModel, every_day: bool = False,
               start=None) -> list[Trade]:
        """The rule's trades, one at a time; every_day=True opens one on every session instead
        (the timing pool), weekday filter ignored. A rule entry still open when the data ends
        holds the one position to the end, so it is counted once and nothing opens after it."""
        wd = spec["entry"]["weekday"]
        out, free = [], pd.Timestamp.min
        for d in self.book.days:
            if start is not None and d < start:
                continue
            if not every_day and (d <= free or (wd is not None and d.weekday() != wd)):
                continue
            was = self.open_at_end
            t = self.trade(spec, d, spread)
            if t is not None:
                out.append(t)
                free = t.exit
            elif not every_day and self.open_at_end > was:
                break
        return out

    def series(self, trades: list[Trade]) -> pd.DataFrame:
        pc = pd.Series(0.0, index=self.index)
        ps = pd.Series(0.0, index=self.index)
        rs = pd.Series(0.0, index=self.index)
        pos = pd.Series(0.0, index=self.index)
        for t in trades:
            for d, (a, b) in t.days.items():
                if d in pc.index:
                    pc[d] += a
                    ps[d] += b
                    rs[d] += b / t.capital
            pos[(self.index >= t.entry) & (self.index <= t.exit)] = 1.0
        return pd.DataFrame({"pnl_close": pc, "pnl_spread": ps, "ret": rs, "pos": pos})


def _stats(frame: pd.DataFrame, trades: list[Trade], ppy: int) -> dict:
    out = {"trades": len(trades), "exposure": float(frame["pos"].mean()) if len(frame) else None}
    for basis in ("close", "spread"):
        p = frame[f"pnl_{basis}"]
        eq = p.cumsum()
        tp = np.array([getattr(t, f"pnl_{basis}") for t in trades])
        out[basis] = {"pnl": float(p.sum()), "max_drawdown": float((eq - eq.cummax()).min()) if len(eq) else None,
                      "win_rate": float((tp > 0).mean()) if len(tp) else None,
                      "avg_trade": float(tp.mean()) if len(tp) else None,
                      "worst_trade": float(tp.min()) if len(tp) else None,
                      "best_trade": float(tp.max()) if len(tp) else None}
    out["sharpe"] = sharpe(frame["ret"].to_numpy(), ppy) if len(frame) > 1 else None
    out["charges"] = float(sum(t.charges_spread for t in trades))
    exits: dict[str, int] = {}
    for t in trades:
        exits[t.kind] = exits.get(t.kind, 0) + 1
    out["exits"] = exits
    return out


def _per_year(frame: pd.DataFrame) -> list[dict]:
    g = frame.groupby(frame.index.year)
    return [{"year": int(y), "pnl_close": float(f["pnl_close"].sum()), "pnl_spread": float(f["pnl_spread"].sum()),
             "return": float(f["ret"].sum())} for y, f in g]


def random_entry(rule: list[Trade], pool: list[Trade], n_perm: int = N_PERM, seed: int = 7) -> dict:
    obs = np.array([t.ret for t in rule])
    pr = np.array([t.ret for t in pool])
    base = {"method": "random entry: same structure, DTE target and exits opened on random "
                      "sessions of the test period (weekday filter dropped); mean trade return",
            "n_trades": len(obs), "pool": len(pr), "n_permutations": n_perm}
    if len(obs) < MIN_TRADES or len(pr) < len(obs):
        return {**base, "p": None, "observed": float(obs.mean()) if len(obs) else None,
                "why": f"{len(obs)} test trades against a pool of {len(pr)}; needs {MIN_TRADES}+"}
    rng = np.random.default_rng(seed)
    nulls = np.array([pr[rng.choice(len(pr), len(obs), replace=False)].mean() for _ in range(n_perm)])
    m = float(obs.mean())
    p = float((np.sum(nulls >= m - 1e-15) + 1) / (n_perm + 1))
    return {**base, "p": p, "observed": m, "null_mean": float(nulls.mean()),
            "null_p95": float(np.percentile(nulls, 95)), "_nulls": nulls}


class OptionsLab:
    """Runs, the trial ledger and the runs file for option strategies."""

    def __init__(self, root: Path, ledger: TrialLedger, store_root=None):
        self.root = Path(root)
        self.ledger = ledger
        self.store_root = store_root
        self._engines: dict[str, tuple[str, Engine]] = {}
        self.fixed: dict[str, Engine] = {}

    @property
    def runs_path(self) -> Path:
        return self.root / "runs.jsonl"

    def engine(self, symbol: str) -> Engine:
        inst = resolve(symbol)
        if inst.id in self.fixed:
            return self.fixed[inst.id]
        days = data.sessions(None, None, self.store_root)
        stamp = f"{len(days)}:{days[-1] if days else None}"
        hit = self._engines.get(inst.id)
        if hit is None or hit[0] != stamp:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            hit = (stamp, Engine(inst, self.store_root, self.root / "spreads.json"))
            self._engines = {inst.id: hit}
        return hit[1]

    def spec(self, model: str | None, spec: dict | None, override: dict | None = None) -> tuple[str, dict]:
        if spec is not None:
            name = str(spec.pop("name", None) or model or "custom")
            return name, models.normalise(spec)
        if model is None:
            raise ValueError("name a model or give a spec")
        try:
            return model, models.get(model, override)
        except KeyError:
            raise ValueError(f"no option model {model!r}; models: {', '.join(models.BUILTIN)}") from None

    def _lines(self) -> list[dict]:
        if not self.runs_path.exists():
            return []
        out = []
        for line in self.runs_path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("id"):
                out.append(r)
        return out

    def _count(self, iid: str, extra=()) -> tuple[SearchTrials, dict]:
        t = self.ledger.trials(iid)
        seen = set(extra)
        for r in self._lines():
            if iid in instrument_ids(r.get("instrument", "")):
                seen |= set(r.get("trial_fps") or [])
        info = {"n": t.n_trials, "source": t.source, "ledger_n": t.n_trials, "runs_n": len(seen),
                "set_by": "ledger", "family": FAMILY}
        if len(seen) <= t.n_trials:
            return t, info
        src = f"{len(seen)} option configurations in the options runs file; the ledger has fewer"
        info.update(n=len(seen), source=src, set_by="runs")
        return SearchTrials(n_trials=len(seen), sharpe_std=t.sharpe_std, source=src), info

    def _config(self, name: str, spec: dict, split: str, iid: str) -> dict:
        return {"kind": KIND, "family": FAMILY, "model": name, "spec": models.sha(spec)[:20],
                "split": split, "symbol": legacy_name(iid)}

    def run(self, symbol: str, model: str | None = None, spec: dict | None = None,
            split: str = DEFAULT_SPLIT, grid: dict | None = None, override: dict | None = None,
            n_perm: int = N_PERM, keep_trades: int = 200) -> dict:
        t0 = time.perf_counter()
        name, spec = self.spec(model, spec, override)
        eng = self.engine(symbol)
        inst, ppy = eng.inst, eng.inst.periods_per_year
        cut = pd.Timestamp(split)
        spread = eng.spread_model(spec)
        eng.notes, eng.open_at_end = set(), 0
        rule = eng.trades(spec, spread)
        still_open = eng.open_at_end
        frame = eng.series(rule)
        build, test = frame[frame.index < cut], frame[frame.index >= cut]
        rule_test = [t for t in rule if t.entry >= cut]
        pool = eng.trades(spec, spread, every_day=True, start=cut)
        timing = random_entry(rule_test, pool, n_perm)
        nulls = timing.pop("_nulls", np.empty(0))

        test_sharpe = sharpe(test["ret"].to_numpy(), ppy) if len(test) > 1 else None
        cfg = self._config(name, spec, str(cut.date()), inst.id)
        fps = [fingerprint(cfg)]
        cells = []
        if grid:
            cells, pbo, gfps = self._grid(eng, name, spec, grid, cut, inst, ppy)
            fps += gfps
        else:
            pbo = {"pbo": None, "reason": "no parameter grid given (two or more axes make a PBO)"}
        self.ledger.record(inst.id, cfg, test_sharpe)
        trials, tinfo = self._count(inst.id, fps)

        dsr = None
        if len(test) >= 20 and test["ret"].std() > 0:
            dsr = deflated_sharpe(test["ret"], n_trials=trials.n_trials,
                                  trial_sharpe_std=trials.sharpe_std, periods=ppy)
        perm = PermutationResult(observed_sharpe=float(timing.get("observed") or 0.0), null_sharpes=nulls,
                                 p_value=float(timing["p"]) if timing.get("p") is not None else 1.0,
                                 n_permutations=n_perm, block_size=1)
        if dsr is not None:
            v = Validation(permutation=perm, deflation=dsr, trials=trials)
            passes, verdict = v.passes, v.verdict()
        else:
            passes, verdict = False, "rejected: fewer than 20 test sessions with P&L to deflate"
        if timing.get("p") is None and dsr is not None:
            verdict = f"rejected: timing test not run ({timing.get('why')}); " + verdict.removeprefix("rejected: ")
            passes = False

        spread.save()
        used: dict[str, int] = {}
        for t in rule:
            for k, n in t.fills.items():
                used[k] = used.get(k, 0) + n
        assumptions = sorted(eng.notes | {t.capital_basis for t in rule if t.capital_basis.startswith("assumed")})
        if used.get("assumed spread"):
            assumptions.append(f"assumed spread on {used['assumed spread']} of the rule's fills "
                               "(no stored snapshot or minute bars that day)")
        if not eng.src.get("verified"):
            assumptions.append(eng.src["source"])
        ts = pd.Timestamp.now(tz="UTC")
        rid = f"{ts:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        record = {
            "id": rid, "ts": ts.isoformat(timespec="seconds"), "kind": KIND, "family": FAMILY,
            "model": name, "describe": models.describe(spec), "hypothesis": spec["hypothesis"],
            "spec": spec, "spec_sha256": models.sha(spec), "symbol": inst.id, "instrument": inst.id,
            "label": inst.label(), "market": inst.market, "currency": inst.currency,
            "periods_per_year": ppy, "bars": "1d", "split": str(cut.date()),
            "data": {"source": eng.src["source"], "verified": eng.src.get("verified"),
                     "first": str(eng.index[0].date()) if len(eng.index) else None,
                     "last": str(eng.index[-1].date()) if len(eng.index) else None,
                     "sessions": len(eng.index), "missing_days": eng.src.get("missing_days", [])},
            "costs": {"name": eng.charge_name, "per": "currency per lot"},
            "fills": {"basis": ["close", "close -/+ half-spread"], **spread.describe(), "used": used},
            "build": _stats(build, [t for t in rule if t.entry < cut], ppy),
            "test": _stats(test, rule_test, ppy),
            "test_sharpe": test_sharpe,
            "build_sharpe": sharpe(build["ret"].to_numpy(), ppy) if len(build) > 1 else None,
            "per_year": _per_year(frame),
            "trials": tinfo, "trial_fps": fps,
            "dsr": dsr.deflated if dsr else None,
            "expected_max_sharpe": dsr.expected_max_sharpe if dsr else None,
            "timing": timing, "p_timing": timing.get("p"),
            "timing_significant": timing.get("p") is not None and timing["p"] < 0.05,
            "n_permutations": n_perm,
            "pbo": pbo, "grid": cells,
            "passes": bool(passes), "verdict": verdict, "gate": "PASS" if passes else "FAIL",
            "assumptions": assumptions,
            "open_at_end": still_open,
            "trade_returns": [t.ret for t in rule_test],
            "trades": [t.row() for t in rule[-keep_trades:]],
            "seconds": round(time.perf_counter() - t0, 2),
        }
        record = clean(record)
        self._store(record, frame)
        return record

    def _grid(self, eng: Engine, name, spec, grid: dict, cut, inst, ppy):
        axes = list(grid.items())
        combos = list(itertools.product(*[v for _, v in axes]))
        if len(combos) > MAX_GRID:
            raise ValueError(f"grid has {len(combos)} cells; at most {MAX_GRID}")
        cells, rets, fps, items = [], {}, [], []
        for vals in combos:
            s = spec
            for (path, _), v in zip(axes, vals):
                s = models.set_path(s, path, v)
            sp = eng.spread_model(s)
            tr = eng.trades(s, sp)
            f = eng.series(tr)
            te = f[f.index >= cut]
            sr = sharpe(te["ret"].to_numpy(), ppy) if len(te) > 1 else None
            cfg = self._config(name, s, str(cut.date()), inst.id)
            fps.append(fingerprint(cfg))
            items.append((cfg, sr))
            key = ",".join(f"{p}={v}" for (p, _), v in zip(axes, vals))
            rets[key] = f["ret"]
            cells.append({"params": dict(zip([p for p, _ in axes], vals)), "test_sharpe": sr,
                          "trades": len([t for t in tr if t.entry >= cut]),
                          "test_pnl_spread": float(te["pnl_spread"].sum())})
            sp.save()
        self.ledger.record_many(inst.id, items)
        if len(axes) < 2:
            return cells, {"pbo": None, "reason": "PBO needs a grid on two or more axes"}, fps
        out = rb.pbo_cscv(rets)
        out.pop("logits", None)
        return cells, out, fps

    def _store(self, record: dict, frame: pd.DataFrame) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root / "returns").mkdir(exist_ok=True)
        frame.to_parquet(self.root / "returns" / f"{record['id']}.parquet")
        line = json.dumps(record, allow_nan=False, separators=(",", ":"))
        with exclusive(self.root / "runs.lock"):
            with self.runs_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def runs(self) -> list[dict]:
        keep = ("id", "ts", "model", "label", "instrument", "split", "test_sharpe", "dsr", "p_timing",
                "passes", "gate", "verdict", "describe")
        return [{k: r.get(k) for k in keep} for r in self._lines()]

    def get(self, rid: str) -> dict:
        r = next((r for r in self._lines() if r["id"] == rid), None)
        if r is None:
            raise KeyError(rid)
        return r
