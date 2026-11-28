"""Paper forward runs: a Lab model that passed its gate, frozen, run on prices it has never seen.

A backtest, however honest its gate, was chosen after looking at its test
period. The only test a chosen model cannot have been fitted to is the
future. Promotion freezes the model (its source, settings, instrument, cost
table and bar frequency) at a timestamp; from then on the runner trades it on
paper, on bars dated after that timestamp only, and writes every signal,
order, refusal, fill and mark to an append-only ledger.

Rules, each pessimistic on purpose:

  * Only a run whose gate passes today (deflated Sharpe at today's trial
    count, timing test) on real prices can be promoted. A model edited since
    its run cannot be: the run no longer describes it. A model edited after
    promotion does not change the forward run, which keeps its frozen copy;
    the edited model needs its own run, pass and promotion.
  * Positions start flat. A signal known at a bar's close acts at the next
    bar's open, charged the dated cost table on that day; daily bars carry
    no bid or ask, so the spread is the cost table's slippage (assumed).
  * The ledger never rewrites a row and refuses rows dated before the first
    forward bar or before its own last row. Rows are hash-chained to a head
    file, so a ledger edited by accident is detected and never appended to.
  * The risk governor checks every paper order and its refusals are rows.
  * Verdicts are given only at the looks fixed at promotion (20, 60 and 120
    sessions), each on exactly that many sessions and kept once written:
    peeking every day and stopping on a good day is a search the deflated
    Sharpe never paid for.

Intraday runs (1- to 30-minute bars) trade one complete session at a time
through the intraday Lab's own simulator and are flat at every session's
end, so a session's rows never wait on a later bar. An intraday model that
holds overnight is refused: its exit would depend on bars not yet seen.

This module's static imports include nothing that can place an order; a test
checks the AST, as for algo/paper.py.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from shunkan._lock import exclusive
from shunkan.algo.fills import Side
from shunkan.algo.risk import RiskGovernor, RiskLimits, limits_from_dict, limits_to_dict
from shunkan.backtest.engine import run_backtest
from shunkan.lab import costing, intraday
from shunkan.lab import lab as lab_mod
from shunkan.markets import label, resolve
from shunkan.script import run_script
from shunkan.stream.parser import Tick

LOOKS = (20, 60, 120)
BAND = (5.0, 95.0)
MC_PATHS = 2000
MIN_BT_TRADES = 5
FID = re.compile(r"\d{8}T\d{6}-[0-9a-f]{8}")
EARLY_OPEN_H = 3
LOSS_LIMIT, DRAWDOWN_LIMIT, MAX_LOSSES, HEADROOM = 0.20, 0.25, 8, 2.0
LIMIT_KEYS = ("max_daily_loss", "max_drawdown", "max_consecutive_losses", "max_position",
              "max_order_qty", "max_gross_exposure", "kill_file")
GRACE_MIN = 30
ASSUMED = [
    "fills at the next bar's open, charged the dated cost table; bars carry no bid or ask, so the "
    "spread is the cost table's slippage (assumed)",
    "positions start flat at promotion; a long signal held at promotion is entered at the first "
    "forward open",
    "position size: whole units of the instrument at the run's capital, no lots or margin",
    "fixed per-order fees (brokerage, a commission, the TAF cap) are charged on each order's own "
    "notional, not as a fraction of the cost table's capital",
    "the risk governor sees one P&L number: its loss limit is on total forward P&L, not per day",
    f"a bar is traded and marked only once it is complete: a later bar exists, or it is {GRACE_MIN} "
    "minutes past the rule's close; a bar marked is never marked again",
    "a past bar restated by a clean ratio (a split or bonus) scales the units held, a fraction "
    "paid as cash at that close; restated lower by up to 20% otherwise is read as a dividend and "
    "credited as cash at the last marked close (inferred); any other restatement stops the run",
]
SAME_TOL, SPLIT_TOL, DIV_FLOOR = 1e-4, 1e-3, 0.8
WARMUP_SESSIONS = 20
ASSUMED_INTRADAY = [
    "fills follow the intraday Lab: a signal at a bar's close fills at the next bar's open; a stop "
    "or target inside a bar fills at its level, stop first; a bar opening through one fills at "
    "that open; minute bars carry no bid or ask, so the spread is the cost table's (assumed)",
    "positions start flat at promotion and are flat at every session's last bar",
    f"a session is traded only once it is complete: {GRACE_MIN} minutes past the rule's close and "
    "its bars reach that close, or a later session's bars exist (a session whose bars end early "
    "is then traded as it stood and its mark says so); its bars are never traded twice",
    f"the model's indicators see up to {WARMUP_SESSIONS} sessions before promotion; those bars "
    "are never traded",
    "position size: whole units at the run's capital, no lots or margin",
    "fixed per-order fees (brokerage, a commission, the TAF cap) are charged on each order's own "
    "notional, not as a fraction of the cost table's capital",
    "the risk governor checks every entry; the model's own exits are always booked; it sees "
    "equity at each session's close, so a loss limit acts from the next entry",
]


class NotPromotable(ValueError):
    pass


class UnknownForward(ValueError):
    pass


class LedgerError(ValueError):
    pass


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canon(x) -> str:
    return json.dumps(lab_mod.clean(x), sort_keys=True, separators=(",", ":"), allow_nan=False)


def _bar_key(t: pd.Timestamp, bars: str) -> str:
    return str(t.date()) if bars == "1d" else pd.Timestamp(t).isoformat()


def _ts(s: str, bars: str) -> pd.Timestamp:
    t = pd.Timestamp(s)
    if bars != "1d" and t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t


class Ledger:
    """Append-only JSONL. Each row carries `seq` and `prev`, the hash of the
    line before it (the first row's `prev` is the run's fingerprint id), and
    a head file beside it holds the row count and the last line's hash, so a
    row edited, dropped or reordered, the last one included, breaks the chain
    and `rows()` says so. The hash is not keyed: it catches an accidental or
    careless edit, not someone who rewrites the chain and the head."""

    def __init__(self, path: Path, anchor: str, after: pd.Timestamp, bars: str):
        self.path, self.anchor, self.after, self.bars = Path(path), anchor, after, bars
        self.head = self.path.with_suffix(".head")

    def _read(self) -> tuple[list[dict], str]:
        text = self.path.read_text(encoding="utf-8") if self.path.exists() else ""
        out, prev = [], self.anchor
        for k, line in enumerate(text.splitlines()):
            try:
                r = json.loads(line)
            except ValueError as exc:
                raise LedgerError(f"ledger row {k} is not JSON") from exc
            if r.get("seq") != k or r.get("prev") != prev:
                raise LedgerError(f"ledger chain broken at row {k}: a past row was edited, "
                                  "dropped or reordered")
            out.append(r)
            prev = _sha(line)[:16]
        try:
            head = json.loads(self.head.read_text(encoding="utf-8")) if self.head.exists() else None
        except ValueError as exc:
            raise LedgerError("the ledger head is not JSON") from exc
        if head is None:
            if out:
                raise LedgerError("the ledger has rows but no head, so its last rows cannot be "
                                  "checked")
        elif head.get("rows") != len(out):
            raise LedgerError(f"the ledger has {len(out)} rows, its head says {head.get('rows')}: "
                              "rows were dropped from or added to its end")
        elif head.get("last") != prev:
            raise LedgerError(f"ledger row {len(out) - 1}, the last, was edited")
        return out, prev

    def rows(self) -> list[dict]:
        return self._read()[0]

    def append(self, rows: list[dict]) -> int:
        if not rows:
            return 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive(self.path.with_suffix(".lock")):
            have, prev = self._read()
            dated = [_ts(r["bar"], self.bars) for r in have if "bar" in r]
            last = max(dated) if dated else None
            last_mark = max((_ts(r["bar"], self.bars) for r in have if r.get("type") == "mark"),
                            default=None)
            lines = []
            for k, r in enumerate(rows, start=len(have)):
                if "bar" in r:
                    t = _ts(r["bar"], self.bars)
                    if t <= self.after:
                        raise LedgerError(f"row dated {r['bar']} is not after promotion "
                                          f"({_bar_key(self.after, self.bars)}); refused")
                    if last is not None and t < last:
                        raise LedgerError(f"row dated {r['bar']} is before the ledger's last row "
                                          f"({_bar_key(last, self.bars)}); past rows are never "
                                          "rewritten")
                    if r.get("type") == "mark" and last_mark is not None and t <= last_mark:
                        raise LedgerError(f"bar {r['bar']} is already marked")
                    last = t
                    if r.get("type") == "mark":
                        last_mark = t
                line = json.dumps(lab_mod.clean({**r, "seq": k, "prev": prev}),
                                  separators=(",", ":"), allow_nan=False)
                lines.append(line)
                prev = _sha(line)[:16]
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write("".join(x + "\n" for x in lines))
            tmp = self.head.with_suffix(".head.tmp")
            tmp.write_text(json.dumps({"rows": len(have) + len(lines), "last": prev}), encoding="utf-8")
            tmp.replace(self.head)
        return len(lines)


def _default_limits(capital: float, ref_price: float) -> dict:
    """Limits scaled to the run's capital. The governor's defaults are sized
    for one NIFTY option lot; a daily model on a stock needs units, not lots.
    The session window is left open because every fill is at a session open
    by construction, and the book check is off because bars have no book."""
    units = int(math.ceil(HEADROOM * capital / ref_price)) if ref_price > 0 else 1
    return {"max_daily_loss": LOSS_LIMIT * capital, "max_drawdown": DRAWDOWN_LIMIT * capital,
            "max_consecutive_losses": MAX_LOSSES, "max_position": units, "max_order_qty": units,
            "max_gross_exposure": HEADROOM * capital, "price_band_pct": 1.0,
            "require_tradeable_book": False, "session_open": "00:00:00",
            "session_close": "23:59:59", "flatten_on_trip": True}


def _limits(capital: float, ref_price: float, given: dict | None) -> dict:
    out = _default_limits(capital, ref_price)
    for k, v in (given or {}).items():
        if k not in LIMIT_KEYS:
            raise NotPromotable(f"limit {k!r}: one of {', '.join(LIMIT_KEYS)}")
        if k == "kill_file":
            out[k] = None if v is None else str(v)
            continue
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v <= 0:
            raise NotPromotable(f"limit {k} must be a positive number; there is no 'unlimited'")
        out[k] = int(v) if k in ("max_consecutive_losses", "max_position", "max_order_qty") else float(v)
    limits_from_dict(out)
    return out


def band(bt_trades: list[float], fwd_trades: list[float], seed: int = 0) -> dict:
    """Where the forward trades' compounded return sits against the backtest's
    own trades drawn k at a time with replacement (k = forward closed trades):
    the 5-95% band of what the backtest says k trades return. Outside it, the
    backtest is not describing the forward run; below it is decay."""
    k, m = len(fwd_trades), len(bt_trades)
    out = {"k": k, "backtest_trades": m, "p5": None, "p50": None, "p95": None,
           "forward": None, "inside": None, "side": None}
    if m < MIN_BT_TRADES:
        return {**out, "reason": f"the backtest had {m} trades; the band needs {MIN_BT_TRADES}"}
    if k == 0:
        return {**out, "reason": "no closed forward trades yet"}
    r = np.asarray(bt_trades, dtype=float)
    rng = np.random.default_rng(seed)
    final = np.prod(1.0 + r[rng.integers(0, m, size=(MC_PATHS, k))], axis=1) - 1.0
    lo, mid, hi = (float(np.percentile(final, p)) for p in (BAND[0], 50.0, BAND[1]))
    fwd = float(np.prod(1.0 + np.asarray(fwd_trades, dtype=float)) - 1.0)
    side = "below" if fwd < lo else "above" if fwd > hi else "inside"
    return {**out, "p5": lo, "p50": mid, "p95": hi, "forward": fwd, "inside": side == "inside",
            "side": side}


def band_series(bt_trades: list[float], per_session: float | None, sessions: int,
                seed: int = 0) -> dict:
    """The band drawn continuously for a chart, never judged: at session s the
    backtest expects k = per_session x s trades, and the 5/50/95% of k trades
    drawn with replacement, compounded, come from one Monte Carlo read at each
    whole k (linear between whole counts). Verdicts stay band() at the looks,
    on the forward's actual trade count."""
    m = len(bt_trades)
    out = {"sessions": [], "expected_trades": [], "p5": [], "p50": [], "p95": [],
           "paths": MC_PATHS, "seed": seed, "trades_per_session": per_session,
           "basis": "compounded return of the backtest's test-period trades (fraction), k drawn "
                    "with replacement at backtest trades per test session x sessions since "
                    "promotion; linear between whole trade counts",
           "reason": None}
    if m < MIN_BT_TRADES:
        return {**out, "reason": f"the backtest had {m} trades; the band needs {MIN_BT_TRADES}"}
    if not per_session or not math.isfinite(per_session) or per_session <= 0:
        return {**out, "reason": "the backtest has no trade rate"}
    s = np.arange(sessions + 1)
    k = per_session * s
    q = _band_q(tuple(float(x) for x in bt_trades), int(math.ceil(k[-1])), seed)
    lo, mid, hi = (np.interp(k, np.arange(q.shape[1]), row) for row in q)
    return {**out, "sessions": s.tolist(), "expected_trades": k.tolist(), "p5": lo.tolist(),
            "p50": mid.tolist(), "p95": hi.tolist()}


@lru_cache(maxsize=32)
def _band_q(trades: tuple, kmax: int, seed: int) -> np.ndarray:
    r = np.asarray(trades, dtype=float)
    rng = np.random.default_rng(seed)
    cum = np.cumprod(1.0 + r[rng.integers(0, len(r), size=(MC_PATHS, kmax))], axis=1) - 1.0
    return np.percentile(np.c_[np.zeros(MC_PATHS), cum], (BAND[0], 50.0, BAND[1]), axis=0)


def _verdict(b: dict, L: int) -> tuple[str, bool | None]:
    if b["inside"] is None:
        return f"no band verdict at {L} sessions: {b['reason']}", None
    span = f"{b['k']} trades: forward {b['forward']:+.2%}, band {b['p5']:+.2%} to {b['p95']:+.2%}"
    if b["side"] == "inside":
        return f"inside the backtest's 5-95% band ({span}); no sign of decay at {L} sessions", False
    if b["side"] == "below":
        return f"decay alarm: below the backtest's 5-95% band ({span})", True
    return (f"above the backtest's 5-95% band ({span}): better than the backtest said, which "
            "still means the backtest is not describing it"), True


class Forward:
    """Forward runs kept under `root` (default: beside the Lab's folder, so
    the offline Lab's throwaway folder holds its own). `bars(meta)` and
    `minute_bars(instrument_id, since)` replace the price sources in tests."""

    def __init__(self, lab, root: Path | None = None, bars=None, minute_bars=None, clock=None):
        self.lab = lab
        self.root = Path(root) if root is not None else Path(lab.root).parent / "forward"
        self._bars_fn, self._minute_fn = bars, minute_bars
        self._clock = clock or (lambda: pd.Timestamp.now(tz="UTC"))

    # -- promotion ---------------------------------------------------------------

    def promote(self, run_id: str, capital: float | None = None, limits: dict | None = None) -> dict:
        lab = self.lab
        if not isinstance(run_id, str) or not lab_mod.RUN_ID.fullmatch(run_id):
            raise lab_mod.UnknownRun(f"no run with id {run_id!r}")
        runs = lab._runs()
        r = next((x for x in runs if x["id"] == run_id), None)
        intra = r is None
        if intra:
            r = next((x for x in intraday._lines(lab)
                      if x.get("id") == run_id and x.get("kind") == intraday.KIND), None)
        if r is None:
            raise lab_mod.UnknownRun(f"no run with id {run_id!r}")
        sym = r["instrument"] if intra else lab_mod._iid(r["symbol"])
        inst = resolve(sym)
        if intra and (r.get("bars") not in intraday.BARS or (r.get("spec") or {}).get("overnight")):
            raise NotPromotable(f"{r['model']} holds positions overnight; forward runs of overnight "
                                "intraday models are not built yet (their exit depends on bars "
                                "not yet seen)")
        judged = intraday.judge(lab, r) if intra else \
            lab._judge(r, *lab._count(sym, runs), inst.periods_per_year)[0]
        if not judged.get("passes"):
            raise NotPromotable(f"{r['model']} on {label(sym)} does not pass its gate today: "
                                f"{judged.get('verdict')}. Only a PASS can be promoted.")
        if (r.get("data") or {}).get("synthetic"):
            raise NotPromotable("the run is on synthetic bars; a forward run needs real prices")
        code = lab._code(r["model"])
        if _sha(code) != r.get("code_sha256"):
            raise NotPromotable(f"{r['model']} was edited after this run; run it again in the Lab "
                                "(a new trial) and promote that run")
        if not intra:
            try:
                lab.bars_for(r["model"], code, "1d")
            except ValueError as exc:
                raise NotPromotable(f"this daily run dropped the model's own rules: {exc}") from exc
        bars = r.get("bars") or "1d"
        c = r.get("costs") or {}
        preset = c.get("preset") or "flat"
        cset = c.get("settings") if preset != "flat" else None
        model = (intraday._cost_model(inst, intraday.spec(code), preset, cset)[0] if intra
                 else costing.model_for(inst, preset, cset))
        cost_id = _sha(_canon({"preset": preset, "name": model.name, "settings": model.settings}))[:16]
        fp = {"model": r["model"], "code_sha256": r["code_sha256"], "instrument": sym,
              "settings": [{k: d.get(k) for k in ("name", "default")}
                           for d in lab._model(r["model"], code)["settings"]],
              "params": r.get("params"), "cost_table": {"id": cost_id, "preset": preset,
                                                        "name": model.name, "settings": cset},
              "bars": bars, "split": r.get("split"), "run_id": run_id}
        fp_id = _sha(_canon(fp))[:16]
        self.root.mkdir(parents=True, exist_ok=True)
        with exclusive(self.root / "promote.lock"):
            same = (fp["code_sha256"], sym, cost_id, bars)
            for m in self._metas():
                f = m["fingerprint"]
                if (f["code_sha256"], f["instrument"], f["cost_table"]["id"], f["bars"]) == same:
                    raise NotPromotable(f"this model is already forward-running on {label(sym)} as "
                                        f"{m['id']}; a second run of the same frozen model is a "
                                        "second look at the same thing")
            expect, ref = self._expectation(r, code, inst, model, bars)
            cap = float(capital) if capital is not None else float(model.settings.get("capital",
                                                                                      costing.CAPITAL))
            if not math.isfinite(cap) or cap <= 0:
                raise NotPromotable("capital must be a positive number")
            lim = _limits(cap, ref, limits)
            now = pd.Timestamp(self._clock()).tz_convert("UTC")
            if bars == "1d":
                after = pd.Timestamp((now + pd.Timedelta(hours=EARLY_OPEN_H)).date())
                first = (f"the first bar dated after {after.date()} (promotion's UTC date, the next "
                         f"day when within {EARLY_OPEN_H} h of midnight UTC, so no forward bar opened "
                         "before promotion)")
            else:
                after, first = now, f"the first bar stamped after {now.isoformat()}"
            fid = f"{now:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
            meta = {"id": fid, "promoted_at": now.isoformat(timespec="seconds"),
                    "forward_after": _bar_key(after, bars), "first_forward_bar": first,
                    "fingerprint": fp, "fingerprint_id": fp_id, "model": r["model"],
                    "hypothesis": r.get("hypothesis"), "instrument": sym, "market": inst.market,
                    "currency": inst.currency, "periods_per_year": inst.periods_per_year, "bars": bars,
                    "bar_minutes": intraday.BARS.get(bars),
                    "capital": cap, "limits": lim, "looks": list(LOOKS), "expectation": expect,
                    "gate_at_promotion": {k: judged.get(k) for k in ("dsr", "expected_max_sharpe",
                                                                     "passes", "verdict")}
                    | {"trials": (judged.get("trials") or {}).get("n"), "p_timing": r.get("p_timing")},
                    "assumed": ASSUMED_INTRADAY if intra else ASSUMED}
            d = self.root / fid
            d.mkdir(parents=True, exist_ok=False, mode=0o700)
            with exclusive(d / "run.lock"):
                (d / "model.shn").write_text(code, encoding="utf-8")
                tmp = d / "run.tmp"
                tmp.write_text(_canon(meta), encoding="utf-8")
                tmp.replace(d / "run.json")
                self._ledger(meta).append([{"type": "promoted", "at": meta["promoted_at"],
                                            "fingerprint_id": fp_id, "capital": cap}])
        return self.show(fid)

    def _expectation(self, r: dict, code: str, inst, model, bars: str) -> tuple[dict, float]:
        """The backtest's own test-period trades, rerun on the run's history
        up to its last bar, so the band compares like with like."""
        if bars != "1d":
            if r.get("trade_returns") is None or not r.get("test_sessions"):
                raise NotPromotable("this intraday run predates stored trades; run it again in the "
                                    "Lab (a new trial) and promote that run")
            tr = [float(x) for x in r["trade_returns"]]
            n = int(r["test_sessions"])
            return ({"test_sessions": n, "trades": len(tr), "trade_returns": tr,
                     "test_sharpe": r.get("test_sharpe"), "trades_per_20_sessions": len(tr) / n * 20,
                     "source": "the intraday run's test-period trades, as stored with the run"},
                    float(r.get("last_close") or 0))
        cut = pd.Timestamp(r["split"])
        _, px, _, sig, test = self.lab._prepare(r["model"], code, r["symbol"], cut)
        last = pd.Timestamp((r.get("data") or {}).get("last") or test.index[-1])
        test = test[test.index <= last]
        bt = run_backtest(test, sig.loc[test.index], lab_mod._cfg(inst, model))
        m = bt.metrics()
        tr = [float(t.return_pct) for t in bt.trades]
        rs = r.get("test_sharpe")
        same = rs is not None and m["sharpe"] is not None and abs(m["sharpe"] - rs) < 1e-6
        return ({"test_sessions": len(test), "trades": len(tr), "trade_returns": tr,
                 "test_sharpe": m["sharpe"], "run_test_sharpe": rs, "max_drawdown": m["max_drawdown"],
                 "trades_per_20_sessions": len(tr) / len(test) * 20 if len(test) else None,
                 "reproduced": same,
                 "source": "the run's test period rerun at promotion" + (
                     "" if same else "; its Sharpe differs from the run's: the stored history "
                     "changed since the run")},
                float(px["close"].iloc[-1]))

    # -- storage -----------------------------------------------------------------

    def _dir(self, fid: str) -> Path:
        if not isinstance(fid, str) or not FID.fullmatch(fid) or not (self.root / fid / "run.json").exists():
            raise UnknownForward(f"no forward run with id {fid!r}")
        return self.root / fid

    def _meta(self, fid: str) -> dict:
        return json.loads((self._dir(fid) / "run.json").read_text(encoding="utf-8"))

    def _metas(self) -> list[dict]:
        if not self.root.exists():
            return []
        out = []
        for p in sorted(self.root.iterdir()):
            if FID.fullmatch(p.name) and (p / "run.json").exists():
                try:
                    out.append(json.loads((p / "run.json").read_text(encoding="utf-8")))
                except ValueError:
                    continue
        return out

    def _ledger(self, meta: dict) -> Ledger:
        bars = meta["bars"]
        return Ledger(self.root / meta["id"] / "ledger.jsonl", meta["fingerprint_id"],
                      _ts(meta["forward_after"], bars), bars)

    # -- the runner --------------------------------------------------------------

    def _prices(self, meta: dict) -> tuple[pd.DataFrame | None, str | None]:
        """The bars, and a note when they may not reach the source's newest."""
        if self._bars_fn is not None:
            return self._bars_fn(meta), None
        if meta["bars"] == "1d":
            return self._daily(meta["instrument"])
        since = _ts(meta["forward_after"], meta["bars"])
        if self._minute_fn is not None:
            return self._minute_fn(meta["instrument"], since), None
        return intraday.forward_bars(meta["instrument"], since, lab=self.lab,
                                     warmup_sessions=WARMUP_SESSIONS), None

    def _daily(self, iid: str) -> tuple[pd.DataFrame | None, str | None]:
        """The Lab's daily history, refreshed when the store was captured
        before the newest complete session closed; a store that lacks that
        session's bar is asked again at most every GRACE_MIN minutes."""
        now = pd.Timestamp(self._clock()).tz_convert("UTC")
        grace = pd.Timedelta(minutes=GRACE_MIN)
        done = _last_session(resolve(iid).market, now)
        since = done[1] + grace if done else now - pd.Timedelta(days=1)
        px, note = self.lab.history(iid, fresh_after=since)
        if note.startswith("synthetic"):
            return None, None
        seen = px.attrs.get("captured_at")
        short = done is not None and px.index[-1].date() < done[0]
        if short and seen is not None and since <= seen < now - grace:
            px, note = self.lab.history(iid, fresh_after=now - grace)
            if note.startswith("synthetic"):
                return None, None
            seen = px.attrs.get("captured_at")
            short = px.index[-1].date() < done[0]
        if seen is None or seen < since:
            return px, f"bars may be stale: not refreshed since the last complete session ({note})"
        if short:
            return px, (f"the source has no bar for {done[0]} yet (its last is "
                        f"{px.index[-1].date()}); asked again at most every {GRACE_MIN} minutes")
        return px, None

    def run_due(self) -> dict:
        """Advance every forward run to the last bar its source has. Safe to
        call as often as a scheduler likes: a bar already marked is skipped,
        and one run is advanced by one caller at a time (its run.lock)."""
        out = []
        for meta in self._metas():
            try:
                with exclusive(self.root / meta["id"] / "run.lock"):
                    out.append({"id": meta["id"], **self._advance(meta)})
            except (LedgerError, ValueError, OSError) as exc:
                out.append({"id": meta["id"], "error": str(exc)})
        return lab_mod.clean({"runs": out, "at": pd.Timestamp(self._clock()).isoformat()})

    def _advance(self, meta: dict) -> dict:
        d, bars = self.root / meta["id"], meta["bars"]
        code = (d / "model.shn").read_text(encoding="utf-8")
        if _sha(code) != meta["fingerprint"]["code_sha256"]:
            raise LedgerError("the frozen model file changed on disk; this forward run is void")
        ledger = self._ledger(meta)
        rows = ledger.rows()
        px, warn = self._prices(meta)
        if px is None or px.empty:
            return {"added": 0, "note": "no data: no real bars from the source (synthetic "
                                        "bars are never traded forward)"}
        if bars != "1d":
            return self._advance_intraday(meta, code, ledger, rows, px)
        px = px.sort_index()
        sig = run_script(code, px).signal
        if sig is None:
            raise LedgerError("the frozen model gives no signal")
        sig = sig.reindex(px.index).fillna(0.0).clip(0.0, 1.0)
        after = _ts(meta["forward_after"], bars)
        idx = px.index if bars == "1d" else (px.index.tz_localize("UTC") if px.index.tz is None
                                            else px.index.tz_convert("UTC"))
        st = _state(meta, rows)
        new = []
        adj = _rebase(st, px, np.array([str(t.date()) for t in idx]))
        if adj:
            _adjust(st, adj)
            new.append(adj)
        inst = resolve(meta["instrument"])
        fp = meta["fingerprint"]["cost_table"]
        model = costing.model_for(inst, fp["preset"], fp.get("settings"))
        gov = _governor(meta, rows + new)
        tripped = gov.tripped
        cap = meta["capital"]
        now = pd.Timestamp(self._clock()).tz_convert("UTC")
        pending = None
        for i in range(1, len(px)):
            t = idx[i]
            if t <= after or (st["last_mark"] is not None and t <= st["last_mark"]):
                continue
            key = _bar_key(t, bars)
            if i == len(px) - 1:
                end = intraday.session_end(inst.market, t)
                if end is None or now < end + pd.Timedelta(minutes=GRACE_MIN):
                    pending = key
                    break
            o, c = float(px["open"].iloc[i]), float(px["close"].iloc[i])
            target = float(sig.iloc[i - 1])
            if target != st["target"]:
                new.append({"type": "signal", "bar": key, "target": target,
                            "from_close_of": _bar_key(idx[i - 1], bars)})
                st["target"] = target
            if not (math.isfinite(o) and o > 0):
                new.append({"type": "skip", "bar": key, "why": "no data: no open price, no order"})
            else:
                day = t.tz_localize(None) if t.tzinfo else t
                if tripped and st["qty"] > 0 and meta["limits"].get("flatten_on_trip", True):
                    new.append(_fill(st, key, Side.SELL, st["qty"], o,
                                     _rates(model, day, o, st["qty"] * o)[1], "flatten on trip"))
                elif target != st["held"]:
                    eq = st["cash"] + st["qty"] * o
                    want = _units(max(eq, 0.0) * target, o, model, day, 0) if target > 0 else 0
                    delta = want - st["qty"]
                    if not delta:
                        st["held"] = target
                    else:
                        side = Side.BUY if delta > 0 else Side.SELL
                        secs = pd.Timestamp(t).timestamp() if t.tzinfo else \
                            pd.Timestamp(t).tz_localize("UTC").timestamp()
                        dec = gov.check(0, side, abs(delta), None, Tick(token=0, ltp=o, mode="ltp"),
                                        st["qty"], int(secs * 1e9), now=secs)
                        new.append({"type": "order", "bar": key, "side": side.value,
                                    "qty": abs(delta), "at": "open", "allowed": dec.allowed,
                                    "reason": dec.reason.value, "detail": dec.detail})
                        if dec.allowed:
                            frac = _rates(model, day, o, abs(delta) * o)[0 if delta > 0 else 1]
                            closed = _fill(st, key, side, abs(delta), o, frac, "signal", target)
                            new.append(closed)
                            if closed.get("trade_net") is not None:
                                gov.observe_round_trip(closed["trade_net"])
            if math.isfinite(c) and c > 0:
                eq = st["cash"] + st["qty"] * c
                new.append({"type": "mark", "bar": key, "close": c, "qty": st["qty"],
                            "cash": st["cash"], "equity": eq, "pnl": eq - cap})
                st["last_mark"] = t
                gov.observe_equity(eq - cap)
            else:
                new.append({"type": "skip", "bar": key, "why": "no data: no close, not marked"})
            if gov.tripped and not tripped:
                s = gov.stats
                new.append({"type": "trip", "bar": key,
                            "reason": s.trip_reason.value if s.trip_reason else None,
                            "detail": s.trip_detail})
                tripped = True
        added = ledger.append(new)
        out = {"added": added, "looks_written": self._looks(meta, ledger)}
        notes = [f"bar {pending} not complete yet; it is traded and marked once it is"] if pending else []
        if warn:
            notes.append(warn)
        if notes:
            out["note"] = "; ".join(notes)
        return out

    def _advance_intraday(self, meta, code, ledger, rows, raw) -> dict:
        """The frozen intraday model on forward minute bars, one complete
        session at a time, by the intraday Lab's own simulator: flat at each
        session's end, so every session starts flat and an earlier session's
        rows never depend on a later bar."""
        inst = resolve(meta["instrument"])
        px = intraday.session_bars(raw, inst, meta["bars"])
        if px.empty:
            return {"added": 0, "note": "no data: no minute bars inside a session"}
        sp = intraday.spec(code)
        sig = run_script(code, px[["open", "high", "low", "close", "volume"]]).signal
        if sig is None:
            raise LedgerError("the frozen model gives no signal")
        sig = sig.reindex(px.index).to_numpy(dtype=float)
        utc = px.index.tz_convert("UTC")
        live = np.asarray(utc > _ts(meta["forward_after"], "1m"))
        px, sig, utc = px[live], sig[live], utc[live]
        if px.empty:
            return {"added": 0, "note": "no bars after promotion yet"}
        fp = meta["fingerprint"]["cost_table"]
        model = intraday._cost_model(inst, sp, fp["preset"], fp.get("settings"))[0]
        buy, sell = intraday._costs(px, model)
        sess = px["_session"].to_numpy()
        days = np.unique(sess)
        expiry = intraday._expiry_days(inst, days) if sp.expiry != "any" else None
        ok = intraday._entry_ok(px, sp, expiry)
        names = px.attrs.get("sources") or []
        st, gov = _state(meta, rows), _governor(meta, rows)
        tripped, cap = gov.tripped, meta["capital"]
        now = pd.Timestamp(self._clock()).tz_convert("UTC")
        step = pd.Timedelta(minutes=int(meta.get("bar_minutes") or intraday.BARS[meta["bars"]]))
        new, pending = [], None
        for j, day in enumerate(days):
            m = sess == day
            sub, at = px[m], utc[m]
            if st["last_mark"] is not None and at[0] <= st["last_mark"]:
                continue
            end = intraday.session_end(inst.market, day)
            full = end is not None and at[-1] + step >= end
            if end is None or now < end + pd.Timedelta(minutes=GRACE_MIN) or not (
                    full or j + 1 < len(days)):
                pending = str(pd.Timestamp(day).date())
                break
            sim = intraday.simulate(sub, sig[m], sp, buy[m], sell[m], ok[m])
            loc = {t: i for i, t in enumerate(sub.index)}
            for tr in sim.trades:
                k, x = loc[pd.Timestamp(tr.entry_time)], loc[pd.Timestamp(tr.exit_time)]
                d, E, X = int(tr.direction), float(tr.entry_price), float(tr.exit_price)
                ein = 0 if d > 0 else 1
                side = Side.BUY if d > 0 else Side.SELL
                back = Side.SELL if d > 0 else Side.BUY
                kk, xk = _bar_key(at[k], "1m"), _bar_key(at[x], "1m")
                qty = _units(max(st["cash"], 0.0), E, model, day, ein)
                if qty <= 0:
                    new.append({"type": "skip", "bar": kk, "why": "equity below one unit"})
                    continue
                cin = _rates(model, day, E, qty * E)[ein]
                cout = _rates(model, day, X, qty * X)[1 - ein]
                secs = at[k].timestamp()
                dec = gov.check(0, side, qty, None, Tick(token=0, ltp=E, mode="ltp"), st["qty"],
                                int(secs * 1e9), now=secs)
                new.append({"type": "order", "bar": kk, "side": side.value, "qty": qty, "at": "open",
                            "allowed": dec.allowed, "reason": dec.reason.value, "detail": dec.detail})
                if not dec.allowed:
                    continue
                new.append(_fill(st, kk, side, qty, E, cin, "signal", float(d)))
                how = ("open" if tr.exit_reason in ("signal", "time stop", "flat_after")
                       or "gap" in tr.exit_reason else
                       "close" if tr.exit_reason == "session close" else "level")
                closed = _fill(st, xk, back, qty, X, cout, tr.exit_reason, 0.0, at=how)
                new.append(closed)
                gov.observe_round_trip(closed["trade_net"])
            c = float(sub["close"].iloc[-1])
            eq = st["cash"] + st["qty"] * c
            src = int(sub["_src"].iloc[-1])
            new.append({"type": "mark", "bar": _bar_key(at[-1], "1m"), "close": c, "qty": st["qty"],
                        "cash": st["cash"], "equity": eq, "pnl": eq - cap,
                        "source": names[src] if src < len(names) else None}
                       | ({} if full else {"bars_end_early": f"the last bar starts {at[-1].isoformat()}, "
                           f"before the rule's close {end.isoformat()}; traded as it stood because a "
                           "later session's bars exist"}))
            st["last_mark"] = at[-1]
            gov.observe_equity(eq - cap)
            if gov.tripped and not tripped:
                s = gov.stats
                new.append({"type": "trip", "bar": _bar_key(at[-1], "1m"),
                            "reason": s.trip_reason.value if s.trip_reason else None,
                            "detail": s.trip_detail})
                tripped = True
        added = ledger.append(new)
        out = {"added": added, "looks_written": self._looks(meta, ledger)}
        if pending:
            out["note"] = f"session {pending} not complete yet; it is traded once it is"
        return out

    def _looks(self, meta: dict, ledger: Ledger) -> list[int]:
        rows = ledger.rows()
        done = {r["look"] for r in rows if r.get("type") == "look"}
        sessions = _sessions(meta, rows)
        out, write = [], []
        for L in meta["looks"]:
            if L in done or len(sessions) < L:
                continue
            s = _stats(meta, rows, L)
            b = band(meta["expectation"]["trade_returns"], s["closed_trade_returns"])
            text, alarm = _verdict(b, L)
            write.append({"type": "look", "session_bar": sessions[L - 1][1], "look": L, "band": b,
                          "stats": {k: v for k, v in s.items() if k != "closed_trade_returns"},
                          "verdict": text, "alarm": alarm})
            out.append(L)
        ledger.append(write)
        return out

    # -- reading -----------------------------------------------------------------

    def show(self, fid: str, tail: int = 50, series: bool = True) -> dict:
        meta = self._meta(fid)
        status, rows, broken = "active", [], None
        try:
            rows = self._ledger(meta).rows()
        except LedgerError as exc:
            status, broken = "ledger broken", str(exc)
        code = (self.root / fid / "model.shn").read_text(encoding="utf-8")
        if _sha(code) != meta["fingerprint"]["code_sha256"]:
            status = "void: the frozen model file changed on disk"
        trip = next((r for r in rows if r.get("type") == "trip"), None)
        if trip and status == "active":
            status = f"halted: risk governor tripped ({trip['reason']}: {trip['detail']})"
        edited = None
        try:
            p = self.lab._path(meta["model"])
            edited = p.exists() and _sha(p.read_text(encoding="utf-8")) != meta["fingerprint"]["code_sha256"]
        except ValueError:
            pass
        s = _stats(meta, rows)
        looks = {r["look"]: r for r in rows if r.get("type") == "look"}
        n = s["sessions"]
        nxt = next((L for L in meta["looks"] if L not in looks), None)
        sched = [{"look": L, "status": "written" if L in looks else "pending",
                  **({k: looks[L][k] for k in ("session_bar", "verdict", "alarm", "band")} if L in looks else
                     {"sessions_to_go": max(L - n, 0)})} for L in meta["looks"]]
        last = looks[max(looks)] if looks else None
        orders = [r for r in rows if r.get("type") == "order"]
        refused: dict[str, int] = {}
        for r in orders:
            if not r["allowed"]:
                refused[r["reason"]] = refused.get(r["reason"], 0) + 1
        verdict = (last["verdict"] if last else
                   f"no verdict until the {nxt}-session look ({n} of {nxt} sessions); verdicts "
                   "come only at the looks fixed at promotion" if nxt else "all looks written")
        return lab_mod.clean({
            **meta, "symbol": label(meta["instrument"]), "status": status, "ledger_error": broken,
            "model_edited_since": edited,
            "model_edited_note": ("the model file was edited after promotion; this forward run "
                                  "keeps its frozen copy, and the edited model needs its own run "
                                  "and promotion") if edited else None,
            "stats": {k: v for k, v in s.items() if k != "closed_trade_returns"},
            "looks": sched, "verdict": verdict, "alarm": last["alarm"] if last else None,
            "risk": {"orders_checked": len(orders), "refused": sum(refused.values()),
                     "refusals": refused, "tripped": trip},
            "ledger_rows": len(rows), "ledger": rows[-tail:] if tail else [],
            **(_series(meta, rows, n) if series else {}),
        })

    def list(self) -> list[dict]:
        out = []
        for meta in self._metas():
            v = self.show(meta["id"], tail=0, series=False)
            out.append({k: v.get(k) for k in ("id", "model", "symbol", "instrument", "bars",
                                               "promoted_at", "status", "capital", "currency",
                                               "verdict", "alarm")}
                       | {k: v["stats"].get(k) for k in ("sessions", "pnl", "pnl_pct", "trades")}
                       | {"looks": [x["look"] for x in v["looks"]],
                          "next_look": next((x["look"] for x in v["looks"] if x["status"] != "written"), None)})
        return lab_mod.clean(out)


def _rates(model, day, price: float, notional: float) -> tuple[float, float]:
    """Buy and sell fractions of one order of `notional` on `day`. The cost
    table turns fixed per-order fees (brokerage, a commission, the TAF cap)
    into fractions at its own capital, as if the whole capital traded; a
    forward run's orders are their own size, so those fees are charged on
    the order's notional instead."""
    if "capital" in model.settings and notional > 0:
        model = replace(model, settings={**model.settings, "capital": float(notional)})
    r = costing.day_rates(model, pd.Timestamp(day), price)
    return r["buy_bps"] / 1e4, r["sell_bps"] / 1e4


def _units(budget: float, price: float, model, day, side: int) -> int:
    """Whole units whose notional and charges, fixed fees on that notional
    included, fit the budget."""
    if not (budget > 0 and price > 0):
        return 0
    q = int(budget // (price * (1.0 + _rates(model, day, price, budget)[side])))
    while q > 0:
        n = int(budget // (price * (1.0 + _rates(model, day, price, q * price)[side])))
        if n >= q:
            return q
        q = n
    return 0


def _fill(st: dict, key: str, side: Side, qty: int, price: float, frac: float, why: str,
          target: float = 0.0, at: str = "open") -> dict:
    """Book one paper fill into the running state; a fill that brings the
    position back to flat closes a trade, whose return is net of every charge.
    The position is sized when the signal's target changes and held between
    changes, not trimmed every bar: daily trims would pay costs the backtest
    never charged."""
    st["held"] = target
    notional = qty * price
    cost = notional * frac
    if st["qty"] == 0:
        st["trade"] = {"in": 0.0, "out": 0.0, "entry": key, "short": side is Side.SELL}
    if side is Side.BUY:
        st["cash"] -= notional + cost
        st["qty"] += qty
        st["trade"]["in"] += notional + cost
    else:
        st["cash"] += notional - cost
        st["qty"] -= qty
        st["trade"]["out"] += notional - cost
    row = {"type": "fill", "bar": key, "side": side.value, "qty": qty, "price": price, "at": at,
           "cost": cost, "cost_bps": frac * 1e4, "why": why, "target": target,
           "qty_after": st["qty"]}
    if st["qty"] == 0 and st.get("trade"):
        t = st.pop("trade")
        basis = t["out"] if t.get("short") else t["in"]
        row.update(trade_entry=t["entry"], trade_net=t["out"] - t["in"],
                   trade_return=(t["out"] - t["in"]) / basis if basis > 0 else None)
    return row


def _ratio(r: float) -> tuple[int, int] | None:
    """`r` (new units per old) as p:q with the smaller side at most 10, the
    shape of a split, bonus or reverse split; None when it is not one."""
    flip = r < 1.0
    x = 1.0 / r if flip else r
    for q in range(1, 11):
        p = round(x * q)
        if p > q and abs(x * q / p - 1.0) <= SPLIT_TOL:
            return (q, p) if flip else (p, q)
    return None


def _rebase(st: dict, px: pd.DataFrame, keys: np.ndarray) -> dict | None:
    """An adjusted price source (yfinance auto_adjust, the store's rebase onto
    its newest capture) restates every past bar after a split or dividend,
    while the ledger holds the units it bought. Compare the last marked close
    with the source's close for that bar now and book the difference, so a
    1:1 bonus is not a 50% loss and a dividend is not dropped."""
    ref = st.get("ref")
    if ref is None:
        return None
    key, was = ref
    hit = np.flatnonzero(keys == key)
    now = float(px["close"].iloc[hit[-1]]) if len(hit) else float("nan")
    if not (math.isfinite(now) and now > 0):
        raise LedgerError(f"the price source has no close for {key}, the last marked bar, so a "
                          "split or dividend since then cannot be checked; not advanced")
    f = now / was
    if abs(f - 1.0) <= SAME_TOL:
        return None
    q = int(st["qty"])
    row = {"type": "adjust", "basis_bar": key, "close_was": was, "close_now": now, "factor": f,
           "qty_before": q, "qty_after": q, "cash": 0.0, "ratio": 1.0}
    if q == 0:
        return {**row, "kind": "restated", "why": "the source restated past bars; nothing held"}
    pq = _ratio(1.0 / f)
    if pq:
        r = pq[0] / pq[1]
        after = int(math.floor(q * r + 1e-9))
        if after < 1:
            raise LedgerError(f"a {pq[0]}:{pq[1]} restatement of {key} leaves less than one unit "
                              "held; not advanced")
        return {**row, "kind": "split", "ratio": r, "split": f"{pq[0]}:{pq[1]}", "qty_after": after,
                "cash": (q * r - after) * now,
                "why": f"{key} restated x{f:.6g}: a split or bonus of {pq[0]} units for every "
                       f"{pq[1]} held (inferred); units scaled, a fraction paid as cash at that "
                       "close (assumed); unit risk limits scale with it"}
    if DIV_FLOOR <= f < 1.0:
        return {**row, "kind": "dividend", "cash": q * was * (1.0 - f),
                "why": f"{key} restated x{f:.6g}, read as a dividend of {was * (1.0 - f):.6g} a unit "
                       "(inferred), credited as cash at the last marked close (assumed)"}
    raise LedgerError(f"the price source restated {key} from {was:.6g} to {now:.6g} (x{f:.6g}): not "
                      "a clean split ratio nor a dividend, so the units held cannot be carried "
                      "over; not advanced")


def _adjust(st: dict, r: dict) -> None:
    st["qty"] = int(r["qty_after"])
    st["cash"] += float(r["cash"])
    if st.get("trade") and r["cash"]:
        st["trade"]["out"] += float(r["cash"])
    st["ref"] = (r["basis_bar"], float(r["close_now"]))


def _last_session(market: str, now: pd.Timestamp):
    """(date, close in UTC) of the newest session whose close plus the grace
    is past `now`; None when the rules registry has no session for the market."""
    top = now.tz_convert("UTC").tz_localize(None).normalize() + pd.Timedelta(days=1)
    for k in range(15):
        d = top - pd.Timedelta(days=k)
        s = intraday.session(market, d)
        if s["close"] is None or s["closed"]:
            continue
        end = intraday.session_end(market, d)
        if end + pd.Timedelta(minutes=GRACE_MIN) <= now:
            return d.date(), end
    return None


def _state(meta: dict, rows: list[dict]) -> dict:
    st = {"cash": float(meta["capital"]), "qty": 0, "target": 0.0, "held": 0.0, "last_mark": None,
          "ref": None}
    for r in rows:
        t = r.get("type")
        if t == "fill":
            _fill(st, r["bar"], Side(r["side"]), int(r["qty"]), float(r["price"]),
                  float(r["cost_bps"]) / 1e4, r["why"], float(r.get("target") or 0.0),
                  r.get("at", "open"))
        elif t == "signal":
            st["target"] = float(r["target"])
        elif t == "mark":
            st["last_mark"] = _ts(r["bar"], meta["bars"])
            st["ref"] = (r["bar"], float(r["close"]))
        elif t == "adjust":
            _adjust(st, r)
    return st


def _governor(meta: dict, rows: list[dict]) -> RiskGovernor:
    """The governor as the ledger left it: a trip stays latched, the peak and
    the losing streak are replayed, so a restart cannot re-arm it. Unit
    limits scale with every split booked, so they keep meaning the same
    money."""
    lim = dict(meta["limits"])
    units = math.prod(float(r["ratio"]) for r in rows if r.get("type") == "adjust")
    for u in ("max_position", "max_order_qty"):
        if u in lim and units != 1.0:
            lim[u] = max(1, int(math.ceil(lim[u] * units - 1e-9)))
    gov = RiskGovernor(limits_from_dict({k: v for k, v in lim.items()
                                          if k in limits_to_dict(RiskLimits())}))
    for r in rows:
        t = r.get("type")
        if t == "mark":
            gov.observe_equity(float(r["pnl"]))
        elif t == "fill" and r.get("trade_net") is not None:
            gov.observe_round_trip(float(r["trade_net"]))
        elif t == "trip":
            gov.trip(_reason(r.get("reason")), r.get("detail") or "")
    return gov


def _reason(v):
    from shunkan.algo.risk import Reason

    try:
        return Reason(v)
    except ValueError:
        return Reason.MANUAL


def _series(meta: dict, rows: list[dict], n: int) -> dict:
    """Per-session forward path and the continuous band to draw it against,
    out to the last look or the sessions run, whichever is further."""
    cap = float(meta["capital"])
    marks = {r["bar"]: r for r in rows if r.get("type") == "mark"}
    closed = [(_ts(r["bar"], meta["bars"]), float(r["trade_return"])) for r in rows
              if r.get("type") == "fill" and r.get("trade_return") is not None]
    path = []
    for i, (day, bar) in enumerate(_sessions(meta, rows), 1):
        upto = [x for t, x in closed if t <= _ts(bar, meta["bars"])]
        eq = float(marks[bar]["equity"])
        path.append({"n": i, "session": day, "bar": bar, "equity": eq, "pnl": eq - cap,
                     "pnl_pct": eq / cap - 1.0, "closed_trades": len(upto),
                     "closed_return": float(np.prod(1.0 + np.asarray(upto)) - 1.0)})
    e = meta.get("expectation") or {}
    rate = e["trades"] / e["test_sessions"] if e.get("test_sessions") else None
    return {"forward_series": {
                "basis": {"pnl_pct": "mark-to-market equity / paper capital - 1 at each session's "
                                     "last mark", "closed_return": "closed forward trades "
                                     "compounded (the looks' basis, comparable with the band)"},
                "points": path},
            "band_series": band_series(e.get("trade_returns") or [], rate,
                                       max(n, max(meta["looks"]))),
            }


def _sessions(meta: dict, rows: list[dict]) -> list[tuple[str, str]]:
    """(session date, last marked bar of it), in order."""
    seen: dict[str, str] = {}
    for r in rows:
        if r.get("type") == "mark":
            seen[str(_ts(r["bar"], meta["bars"]).date())] = r["bar"]
    return list(seen.items())


def _stats(meta: dict, rows: list[dict], upto: int | None = None) -> dict:
    cap = float(meta["capital"])
    sess = _sessions(meta, rows)
    if upto is not None:
        sess = sess[:upto]
    last_bar = sess[-1][1] if sess else None
    marks = {r["bar"]: r for r in rows if r.get("type") == "mark"}
    eq = np.array([float(marks[b]["equity"]) for _, b in sess], dtype=float)
    lim = _ts(last_bar, meta["bars"]) if last_bar else None
    trades = [r for r in rows if r.get("type") == "fill" and r.get("trade_return") is not None
              and (lim is None or _ts(r["bar"], meta["bars"]) <= lim)]
    out = {"sessions": len(sess), "first": sess[0][0] if sess else None,
           "last": sess[-1][0] if sess else None, "equity": float(eq[-1]) if len(eq) else cap,
           "pnl": float(eq[-1] - cap) if len(eq) else 0.0,
           "pnl_pct": float(eq[-1] / cap - 1.0) if len(eq) else 0.0,
           "sharpe": None, "max_drawdown": None, "trades": len(trades),
           "closed_trade_returns": [float(r["trade_return"]) for r in trades],
           "expected_trades": None}
    e = meta.get("expectation") or {}
    if e.get("trades_per_20_sessions") is not None:
        out["expected_trades"] = e["trades_per_20_sessions"] * len(sess) / 20.0
    if len(eq):
        path = np.concatenate([[cap], eq])
        out["max_drawdown"] = float((path / np.maximum.accumulate(path) - 1.0).min())
        r = path[1:] / path[:-1] - 1.0
        sd = r.std(ddof=1) if len(r) > 1 else 0.0
        if len(r) > 1 and sd > 0:
            out["sharpe"] = float(r.mean() / sd * math.sqrt(meta["periods_per_year"]))
    return out
