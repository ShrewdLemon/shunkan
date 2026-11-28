"""The Lab: written-down models run on any instrument, scored so they can fail.

Every run is long/flat, charged by its market's dated cost table (lab.costing;
"flat" keeps the old 5 + 5 bps a side), built before the split and tested
after it, counted in the trial ledger under the instrument's one id
(RELIANCE and RELIANCE.NS are one count, one history, one board row), and
kept. Sharpe and every other annualised number use the instrument's market's
bars a year: 252 on an exchange, 365 for crypto, 260 for currencies. The board ranks by the
deflated Sharpe recomputed against today's trial count, not the count when the
run happened: the first model tried must not keep the pass it got for being
first.

A robustness run searches the model's declared settings, and every result it
shows is a trial: each cell of the parameter map (seen on the build and test
maps), each jitter draw (seen in its distribution), and each walk-forward
design (one in-sample years x out-of-sample months pair, rolling or anchored)
is one ledger configuration on the symbol. A walk-forward design is one trial,
not one per in-sample window backtest: the window searches are one selection
procedure whose output is already out of sample, and counting them (about
12,000 per symbol) would wreck every other model's deflated Sharpe without
measuring any choice the user made. The stage-1 run inside it is deflated
after the search is recorded, so the search is counted against it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import time
import uuid
from dataclasses import replace
from datetime import date
from importlib import resources
from pathlib import Path

import numpy as np
import pandas as pd

from shunkan._lock import exclusive
from shunkan._paths import reserved
from shunkan.backtest import robustness as rb
from shunkan.backtest import scoreboard as sb
from shunkan.backtest.engine import BacktestConfig, run_backtest
from shunkan.backtest.trials import TrialLedger, fingerprint
from shunkan.backtest.validate import (PermutationResult, SearchTrials, Validation, deflated_sharpe,
                                       validate)
from shunkan.lab import audit as data_audit
from shunkan.lab import costing, regimes, tradable
from shunkan.data import listings
from shunkan.data.provider import NoData, SyntheticProvider
from shunkan import markets
from shunkan.markets import (Instrument, candidates, default_symbols, instrument_id, instrument_ids,
                             label, legacy_name, resolve)
from shunkan.script import run_script
from shunkan.script import settings as declared_settings
from shunkan.script.engine import MAX_SOURCE_CHARS, ScriptError
from shunkan.store import HistoryArchive

CFG = BacktestConfig(allow_short=False)
NAME = re.compile(r"[a-z0-9_]{1,40}")
RUN_ID = re.compile(r"\d{8}T\d{6}-[0-9a-f]{8}")
SYMBOL = re.compile(r"[A-Z0-9^&._=:-]{1,30}")
DEFAULT_SPLIT = "2020-01-01"
OFFER_AT = 0.6
MIN_TEST = 80
STALE_DAYS = 5
COLS = ["open", "high", "low", "close", "volume"]
LABELS = {"green": "likely fine", "amber": "possibly overfit", "red": "probably overfit"}
CURVES = ("equity", "hold_equity", "tradable_equity")
SUMMARY = ("id", "test_sharpe", "build_sharpe", "hold_sharpe", "dsr", "expected_max_sharpe",
           "p_timing", "timing_significant", "passes", "verdict", "trials")
WF_IS_YEARS, WF_OOS_MONTHS, WF_DEFAULT = (2, 3, 4), (6, 12), (3, 12)
JITTER_PCT, JITTER_N, JITTER_MIN = 0.10, 50, 10
DSR_BAR = 0.95
MIN_BUILD = 252
UNLISTED_TTL = 900
ROBUST = "robustness"
SETTING_KEYS = ("name", "default", "lo", "hi", "step", "values", "int")


class UnknownModel(ValueError):
    pass


class NoHypothesis(ValueError):
    pass


class UnknownRun(ValueError):
    pass


class ShortBuild(ValueError):
    """Too little history before the split to search on. `offer` is a split
    that leaves enough on both sides, or None; using it is a new trial."""

    def __init__(self, msg: str, offer: str | None):
        super().__init__(msg)
        self.offer = offer


def _iid(key: str) -> str:
    return instrument_id(key)


def _label_or(sym) -> str | None:
    """A cross-check's label for the funnel step, the spelling as given when it
    does not resolve."""
    if not sym:
        return None
    try:
        return label(sym)
    except ValueError:
        return str(sym)


def _show(r: dict) -> dict:
    """A stored record as the API shows it: `symbol` is the spelling that
    reads back as the instrument from the home market, `instrument` its id."""
    iid = _iid(r["symbol"])
    return {**r, "symbol": label(iid), "instrument": iid}


def _cfg(inst: Instrument, model: costing.CostModel | None = None) -> BacktestConfig:
    costs = None if model is None or model.flat else model
    return replace(CFG, periods_per_year=inst.periods_per_year, costs=costs)


def _cost_key(model: costing.CostModel, settings: dict | None) -> dict:
    """What a trial's fingerprint adds for its costs: nothing for "flat", so
    every run made before cost tables keeps its identity; the preset and any
    settings otherwise, so another cost table is another trial."""
    if model.flat:
        return {}
    return {"costs": model.preset, **({"cost_settings": dict(settings)} if settings else {})}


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
    return x


def _gauge(v, lo, hi) -> dict:
    """QuantConnect's research-guide bands; the upper edge of each band is in it."""
    band = "green" if v <= lo else "amber" if v <= hi else "red"
    return {"value": v, "bands": [lo, hi], "band": band, "label": LABELS[band]}


def _weekly(equity: pd.Series) -> list:
    """Last bar of each week, dated by that bar, so no point sits past the data."""
    e = (equity / equity.iloc[0]).dropna()
    e = e.groupby(e.index.to_period("W")).tail(1)
    return [[str(d.date()), round(float(v), 4)] for d, v in e.items()]


def board_order(rows: list[dict]) -> list[dict]:
    """DSR first, then test Sharpe, both descending, missing last. DSR is
    compared at the two decimals the board shows: after a big search most
    rows deflate to 0.00 (1e-11 against 0), and an order set by digits nobody
    can see reads as no order at all. A DSR above the bar always ranks above
    one at or below it, so the 0.95 bucket cannot put a failing 0.946 over a
    passing 0.954."""
    def key(r):
        d, t = r.get("dsr"), r.get("test_sharpe")
        if d is None:
            return (1, False, 0.0, t is None, -(t or 0.0))
        return (0, d <= DSR_BAR, -round(d, 2), t is None, -(t or 0.0))
    return sorted(rows, key=key)


def _lean(r: dict) -> dict:
    """A board row: the cost table and the tradable's by name, not period by
    period, and no regime table; GET /api/lab/costs/{symbol} and the run
    itself carry them."""
    out = dict(r)
    c = r.get("costs")
    if isinstance(c, dict):
        out["costs"] = {k: c.get(k) for k in ("preset", "name", "market", "currency")}
    out.pop("regimes", None)
    t = r.get("tradable")
    if isinstance(t, dict):
        out["tradable"] = {**{k: v for k, v in t.items() if k != "costs"},
                           "costs": (t.get("costs") or {}).get("name")}
    return out


def _sharpe(metrics: dict | None):
    return metrics.get("sharpe") if metrics else None


def _sha(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class Lab:
    def __init__(self, root: Path, provider, ledger: TrialLedger, archive: HistoryArchive):
        self.root = Path(root)
        self.provider, self.ledger, self.archive = provider, ledger, archive
        self.models_dir = self.root / "models"
        self.runs_path = self.root / "runs.jsonl"
        self._listing: dict[str, tuple[bool, float]] = {}
        self._why: dict[str, str] = {}
        self._probed: dict[str, pd.DataFrame] = {}
        self._tradables: dict = {}

    def _now(self) -> pd.Timestamp:
        return pd.Timestamp.now(tz="UTC")

    def _seed(self) -> None:
        if self.models_dir.exists() and any(self.models_dir.glob("*.shn")):
            return
        self.models_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for f in resources.files("shunkan.lab").joinpath("examples").iterdir():
            if f.name.endswith(".shn"):
                with resources.as_file(f) as src:
                    shutil.copyfile(src, self.models_dir / f.name)

    def _path(self, name: str) -> Path:
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError(f"model name {name!r}: use 1-40 lowercase letters, digits or _")
        if reserved(name):
            raise ValueError(f"model name {name!r} is a Windows device name; pick another")
        p = (self.models_dir / f"{name}.shn").resolve()
        if p.parent != self.models_dir.resolve():
            raise ValueError(f"model name {name!r} points outside the models folder")
        return p

    @staticmethod
    def _model(name: str, code: str) -> dict:
        try:
            declared = [{k: d[k] for k in SETTING_KEYS} for d in declared_settings(code)]
        except ScriptError:
            declared = []
        return {"name": name, "code": code, "code_sha256": _sha(code), "hypothesis": sb.hypothesis(code),
                "params": sb.param_count(code), "lint": sb.lint(code), "settings": declared}

    def models(self) -> list[dict]:
        self._seed()
        return [self._model(p.stem, p.read_text(encoding="utf-8"))
                for p in sorted(self.models_dir.glob("*.shn")) if NAME.fullmatch(p.stem)]

    def presets(self) -> list[dict]:
        """The six old BTL presets as long/flat Lab models with declared settings.
        They are not seeded into the models folder: a preset becomes a model,
        and starts counting trials, only when someone opens it in the Lab."""
        out = []
        for f in sorted(resources.files("shunkan.lab").joinpath("examples", "presets").iterdir(),
                        key=lambda f: f.name):
            if f.name.endswith(".shn") and NAME.fullmatch(f.name[:-4]):
                out.append(self._model(f.name[:-4], f.read_text(encoding="utf-8")))
        return out

    def save(self, name: str, code: str) -> dict:
        p = self._path(name)
        if not isinstance(code, str):
            raise ValueError("model code must be text")
        if len(code) > MAX_SOURCE_CHARS:
            raise ValueError(f"model is longer than {MAX_SOURCE_CHARS:,} characters")
        self._seed()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(code, encoding="utf-8")
        tmp.replace(p)
        return self._model(name, code)

    def instrument(self, symbol: str) -> Instrument:
        """A bare ticker goes to the home market when it lists it, else to the
        first market that does (markets.FALLBACK); `note` says which, and on
        what evidence."""
        sym = str(symbol).strip().upper()
        if not SYMBOL.fullmatch(sym):
            raise ValueError(f"symbol {symbol!r} is not a ticker")
        inst = resolve(sym, listed=self._listed)
        why = [f"{i.split(':', 1)[0]}: {self._why[i]}" for i in candidates(sym)
               if inst.note and i in self._why]
        return replace(inst, note=f"{inst.note} ({'; '.join(why)})") if why else inst

    def _listed(self, iid: str) -> bool | None:
        """Whether a market lists the instrument: the exchange's own contract
        master kept in the store (NSE, BSE), else store rows that are this
        listing's series (audit.screen: a US-calendar file named AAPL is not
        NSE's AAPL), else rows from the provider (synthetic bars list
        everything, so they are never asked). An empty answer is no answer:
        Yahoo gives the same empty frame for an unknown ticker and for a
        hiccup (INFY.NS came back empty on 20-Sep-2026), so it never moves a
        ticker to another market. A yes is kept for the session, a no or an
        empty answer for UNLISTED_TTL seconds; a failed check is no answer
        and is not kept. The master is read before that memory, so one that
        lands mid-session (the server archives it soon after it starts) overrides
        an earlier empty answer at once. The rows a check fetched are kept for
        the history read that follows it."""
        market, code = iid.split(":", 1)
        master = listings.lists(market, code, root=self.archive.root.parent)
        if master is not None:
            self._why[iid] = f"{'listed' if master[0] else 'not listed'} in its contract master of {master[1]}"
            return master[0]
        hit, now = self._listing.get(iid), time.monotonic()
        if hit and (hit[0] or now - hit[1] < UNLISTED_TTL):
            return hit[0]
        if market == "NSE" and code in self._nse_names():
            ok = True
            self._why[iid] = "in NSE's index constituent lists"
        elif self._frame(self.archive.read(iid), resolve(iid)) is not None:
            ok = True
        elif isinstance(self.provider, SyntheticProvider):
            ok = False
        else:
            try:
                df = self.provider.history(iid, period="max", interval="1d")
            except NoData:
                df = None
            except Exception:
                return None
            ok = df is not None and not df.empty
            if ok:
                self._probed[iid] = df
            else:
                why = "the source gave an empty answer, which is not taken as 'not listed'"
                if market == markets.home_market():
                    alt = next(m for m in ("US", "NSE") if m != market)
                    why += f"; to read another market's listing, name it ({alt}:{code})"
                self._why[iid], ok = why, None
        self._listing[iid] = (ok, now)
        return ok

    @staticmethod
    def _nse_names() -> set[str]:
        try:
            from shunkan.data.constituents import cached_universe

            return {c.symbol for c in cached_universe(("NIFTY50", "BANKNIFTY")) or ()}
        except Exception:
            return set()

    def history(self, symbol: str, fresh_after: pd.Timestamp | None = None) -> tuple[pd.DataFrame, str]:
        """Store first, when it is fresh and holds the full history: the
        background sync keeps a 1-year file fresh, and a fresh store is not a
        long one until a full-history fetch has been kept (archive.full). The
        provider fills a gap, a store gone stale or a store never fetched in
        full, and what it fetches is kept; synthetic bars are used but never
        kept. `fresh_after` (UTC): a store whose newest bar was captured
        before it is also refreshed (a forward run's last complete session)."""
        inst = self.instrument(symbol)
        if inst.yahoo is None:
            raise ValueError(f"{inst.id} has no daily history source yet")
        raw = self.archive.read(inst.id)
        stored = self._frame(raw, inst)
        age = (date.today() - stored.index[-1].date()).days if stored is not None else None
        whole = inst.id in self.archive.full()
        if stored is None and raw is not None and not raw.empty:
            gone = data_audit.screen_note(data_audit.screen(inst.market, raw)[1])
            inst = replace(inst, note="; ".join(x for x in (inst.note, f"the store's {len(raw):,} "
                                                f"rows are not this listing: {gone}") if x))
        seen = stored.attrs.get("captured_at") if stored is not None else None
        behind = fresh_after is not None and stored is not None and (seen is None or seen < fresh_after)
        if stored is not None and age <= STALE_DAYS and whole and not behind:
            return stored, self._note("store", stored)
        why = (f"stale by {age} days" if stored is not None and age > STALE_DAYS
               else f"only {len(stored):,} days" if stored is not None else "")
        if stored is not None and not whole and age <= STALE_DAYS:
            why += "; full history not fetched"
        if behind and age <= STALE_DAYS and whole:
            when = seen.isoformat(timespec="minutes") if seen is not None else "at an unknown time"
            why = f"captured {when}, before {fresh_after.isoformat(timespec='minutes')}"
        synthetic = isinstance(self.provider, SyntheticProvider)
        if stored is not None and synthetic:
            return stored, self._note("store", stored, f"{why}; offline, not refreshed")
        hint = f"; {inst.note}" if inst.note else ""
        verb = "refresh" if age is not None and (age > STALE_DAYS or (behind and whole)) else \
            "full-history fetch"
        try:
            df = self._probed.pop(inst.id, None)
            if df is None:
                df = self.provider.history(inst.id, period="max", interval="1d")
        except Exception as exc:
            if stored is None:
                raise ValueError(f"no history for {inst.id} ({inst.yahoo}): {exc}{hint}") from exc
            tail = f": {exc}" if verb != "refresh" else f"; refresh failed: {exc}"
            return stored, self._note("store", stored, f"{why}{tail}")
        if df is None or df.empty:
            if stored is None:
                raise ValueError(f"no history for {inst.id} ({inst.yahoo}){hint}")
            return stored, self._note("store", stored, f"{why}; {verb} returned nothing")
        if synthetic:
            df = df.rename(columns=str.lower)[COLS].astype(float)
            return df, self._note("synthetic (offline)", df, "not real prices")
        src = getattr(self.provider, "history_source", None) or "unknown"
        self.archive.upsert(inst.id, df, src, full=True)
        kept = self.archive.read(inst.id)
        fresh = self._frame(kept, inst)
        if fresh is None:
            gone = data_audit.screen_note(data_audit.screen(inst.market, kept)[1])
            raise ValueError(f"no usable history for {inst.id} ({inst.yahoo}): {gone}{hint}")
        return fresh, self._note(f"fetched from {src} into store", fresh)

    @staticmethod
    def _frame(raw: pd.DataFrame | None, inst: Instrument) -> pd.DataFrame | None:
        """The store's rows as the Lab scores them: rows that are not the
        instrument's (audit.screen) left out, the store itself untouched."""
        if raw is None or raw.empty or "close" not in raw:
            return None
        raw, report = data_audit.screen(inst.market, raw)
        if raw.empty:
            return None
        df = raw.set_index(pd.DatetimeIndex(pd.to_datetime(raw["date"]))).sort_index()
        df = df.reindex(columns=COLS).astype(float).dropna(subset=["close"])
        df.index.name = None
        df.attrs["source"] = str(raw["source"].iloc[-1]) if "source" in raw else "unknown"
        df.attrs["screen"] = report
        df.attrs["captured_at"] = Lab._captured(raw, df.index[-1]) if len(df) else None
        return df if len(df) else None

    @staticmethod
    def _captured(raw: pd.DataFrame, last: pd.Timestamp) -> pd.Timestamp | None:
        if "captured_at" not in raw:
            return None
        at = raw.loc[pd.to_datetime(raw["date"]).to_numpy() == last.to_datetime64(), "captured_at"]
        t = pd.to_datetime(at, errors="coerce", utc=True).max() if len(at) else pd.NaT
        return None if pd.isna(t) else t

    @staticmethod
    def _note(where: str, df: pd.DataFrame, extra: str = "") -> str:
        src = df.attrs.get("source")
        head = f"{where} ({src})" if where == "store" and src else where
        span = f"{df.index[0].date()} to {df.index[-1].date()}, {len(df):,} days"
        rep = df.attrs.get("screen")
        tail = [x for x in (extra, data_audit.screen_note(rep) if rep else "") if x]
        return f"{head}: {span}" + "".join(f"; {x}" for x in tail)

    @staticmethod
    def _screened(px: pd.DataFrame) -> dict | None:
        rep = px.attrs.get("screen")
        if not rep:
            return None
        u = rep.get("unchecked")
        return {"foreign": sum(f["rows"] for f in rep.get("foreign", [])),
                "closed_days": len(rep["closed_days"]), "omitted": len(rep["omitted"]),
                "calendar": rep["calendar"], "unchecked": u["rows"] if u else 0}

    def _code(self, name: str) -> str:
        p = self._path(name)
        self._seed()
        if not p.exists():
            raise UnknownModel(f"no model named {name!r}")
        code = p.read_text(encoding="utf-8")
        if sb.hypothesis(code) is None:
            raise NoHypothesis(f"{name} has no '# hypothesis:' line. Write down what should "
                             "happen before running it, or any result will look expected.")
        return code

    def _prepare(self, name: str, code: str, symbol: str, cut: pd.Timestamp):
        px, note = self.history(symbol)
        sig = run_script(code, px).signal
        if sig is None:
            raise ValueError(f"{name} never calls long_when, short_when or exit_when")
        test = px[px.index >= cut]
        inst = self.instrument(symbol)
        if len(test) < MIN_TEST:
            raise ValueError(f"{inst.label()}: only {len(test)} days after {cut.date()}; "
                             f"the timing test needs {MIN_TEST}")
        return inst, px, note, sig, test

    @staticmethod
    def split_offer(px: pd.DataFrame) -> str | None:
        """The date 60% into the history, when that leaves a full build and a
        test the timing test can read; None when the history is too short."""
        k = int(len(px) * OFFER_AT)
        if k < MIN_BUILD or len(px) - k < MIN_TEST:
            return None
        return str(px.index[k].date())

    def split_info(self, symbol: str, split: str = DEFAULT_SPLIT) -> dict:
        px, note = self.history(symbol)
        inst, cut = self.instrument(symbol), pd.Timestamp(split)
        build = int((px.index < cut).sum())
        return clean({"symbol": inst.label(), "instrument": inst.id, "split": str(cut.date()),
                      "build_days": build, "test_days": len(px) - build, "min_build": MIN_BUILD,
                      "offer": self.split_offer(px) if build < MIN_BUILD else None,
                      "data": note})

    def audit(self, symbol: str) -> dict:
        """The data audit of the series a run on `symbol` would use: the
        store's rows as kept (every capture, rebasing factors and all), read
        after the usual refresh; offline bars are audited but say so."""
        px, note = self.history(symbol)
        inst = self.instrument(symbol)
        raw = self.archive.read(inst.id)
        if raw is None or raw.empty:
            raw = px.rename_axis("date").reset_index()
            raw["source"] = px.attrs.get("source", note.split(":")[0])
        out = data_audit.audit(inst, raw, note)
        rep = px.attrs.get("screen")
        if rep:
            out["lab_screen"] = {**rep, "foreign": rep.get("foreign", [])[:data_audit.SHOW],
                                 "closed_days": rep["closed_days"][:data_audit.SHOW],
                                 "omitted": rep["omitted"][:data_audit.SHOW],
                                 "note": "rows the Lab leaves out before scoring; the store keeps them"}
        return clean(out)

    def cost_table(self, symbol: str, split: str = DEFAULT_SPLIT,
                   costs: str = costing.DEFAULT_PRESET, cost_settings: dict | None = None) -> dict:
        """The cost table a run on `symbol` would be charged over its test period."""
        px, note = self.history(symbol)
        inst = self.instrument(symbol)
        test = px[px.index >= pd.Timestamp(split)]
        model = costing.model_for(inst, costs, cost_settings)
        return clean({"symbol": inst.label(), "instrument": inst.id,
                      "split": str(pd.Timestamp(split).date()), "data": note,
                      **model.table(test.index, test["close"].to_numpy())})

    def run(self, name: str, symbols=None, split: str = DEFAULT_SPLIT,
            costs: str = costing.DEFAULT_PRESET, cost_settings: dict | None = None,
            bars: str | None = None) -> list[dict]:
        """`symbols` defaults to the home market's flagship and its peer;
        `costs` is the preset ("market": the instrument's dated cost table,
        "flat": 5 + 5 bps a side), `cost_settings` its settings. `bars`
        defaults to the model's '# bars:' line, else "1d"; other than "1d" it
        runs on minute bars (lab.intraday), where the daily default split
        means the intraday one."""
        code = self._code(name)
        bars = self.bars_for(name, code, bars)
        if bars != "1d":
            from shunkan.lab import intraday

            cut = None if split == DEFAULT_SPLIT else split
            return [intraday.run(self, name, s, cut, costs, cost_settings, bars)
                    for s in (default_symbols() if symbols is None else symbols)]
        cut = pd.Timestamp(split)
        symbols = default_symbols() if symbols is None else symbols
        prepared = [self._prepare(name, code, symbol, cut) for symbol in symbols]
        return [self._run_one(name, code, inst, px, note, sig, test, cut,
                              costing.model_for(inst, costs, cost_settings), cost_settings)
                for inst, px, note, sig, test in prepared]

    @staticmethod
    def bars_for(name: str, code: str, bars: str | None) -> str:
        """The bars a run of `code` uses: `bars` as asked, else its '# bars:'
        line, else daily. A daily run of a model that writes intraday rules
        is refused: the daily engine reads none of them."""
        from shunkan.lab import intraday

        try:
            sp, bad = intraday.spec(code), None
        except ValueError as exc:
            sp, bad = None, str(exc)
        found = sorted(sp.lines, key=sp.lines.get) if sp else []
        if bars is None:
            bars = sp.bars if sp and sp.bars else "1d"
        if bars == "1d" and (found or bad):
            what = bad or ", ".join(f"'# {k}:' (line {sp.lines[k]})" for k in found)
            raise ValueError(f"{name} writes intraday rules the daily Lab does not run: {what}; "
                             "name its bars ('# bars: 1m') or run it on minute bars")
        return bars

    def _run_one(self, name, code, inst, px, note, sig, test, cut, model=None,
                 cost_settings=None) -> dict:
        model = model or costing.model_for(inst, "flat")
        cfg, sym, ppy = _cfg(inst, model), inst.id, inst.periods_per_year
        build = px[px.index < cut]
        sig_t = sig.loc[test.index]
        bt_b = run_backtest(build, sig.loc[build.index], cfg).metrics() if len(build) > 1 else None
        bt = run_backtest(test, sig_t, cfg)
        hold = run_backtest(test, pd.Series(1.0, index=test.index), cfg)
        m, hm = bt.metrics(), hold.metrics()
        bar = test["close"].pct_change().fillna(0.0)

        split = str(cut.date())
        sha = _sha(code)
        self.ledger.record(sym, {"kind": "lab", "model": name, "code": sha, "split": split,
                                 "symbol": legacy_name(sym), **_cost_key(model, cost_settings)},
                           m["sharpe"])
        trials, tinfo = self._count(sym, self._runs(), {(sha, split)})
        v = validate(bt, search=trials, bar_returns=bar)

        trad = tradable.block(self, inst, sig, test.index, m, hm, cut, model.preset, cost_settings)
        full = run_backtest(px, sig, cfg)
        full_hold = run_backtest(px, pd.Series(1.0, index=px.index), cfg)
        ts = self._now()
        rid = f"{ts:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        record = {
            "id": rid, "ts": ts.isoformat(timespec="seconds"), "model": name, "symbol": sym,
            "market": inst.market, "currency": inst.currency, "periods_per_year": ppy,
            "code_sha256": sha, "hypothesis": sb.hypothesis(code), "params": sb.param_count(code),
            "lint": sb.lint(code), "split": split,
            "data": {"note": note, "synthetic": isinstance(self.provider, SyntheticProvider)
                     and "synthetic" in note, "first": str(px.index[0].date()),
                     "last": str(px.index[-1].date()), "days": len(px),
                     "screened": self._screened(px)},
            "test_sharpe": m["sharpe"], "build_sharpe": _sharpe(bt_b), "hold_sharpe": hm["sharpe"],
            "build": bt_b, "test": m, "hold": hm,
            "sharpe_ci": list(sb.sharpe_ci(bt.returns, ppy)),
            "time_under_water": sb.time_under_water(bt.equity),
            "top_trades": sb.top_trades_share(bt.trades),
            "per_year": sb.per_year(bt.returns, hold.returns),
            "turnover": sb.turnover(bt.positions, ppy), "exposure": m["exposure"],
            "cost_stress": sb.cost_stress(test, sig_t, base=cfg),
            "costs": model.table(test.index, test["close"].to_numpy()),
            "tradable": {k: v for k, v in trad.items() if k != "equity"},
            "regimes": regimes.table(inst.market, bt.returns, hold.returns, ppy),
            "breakeven_bps": sb.breakeven_bps(test, sig_t, base=cfg),
            "trials": tinfo,
            "dsr": v.deflation.deflated, "expected_max_sharpe": v.deflation.expected_max_sharpe,
            "p_timing": v.permutation.p_value, "timing_significant": v.permutation.significant,
            "timing_sharpe": v.permutation.observed_sharpe,
            "n_permutations": v.permutation.n_permutations,
            "passes": v.passes, "verdict": v.verdict(),
            "in_market_now": bool(sig.clip(lower=0).shift(1).fillna(0.0).iloc[-1] > 0),
        }
        frame = pd.DataFrame({"ret": bt.returns, "pos": bt.positions, "bar": bar})
        curves = {"equity": _weekly(full.equity), "hold_equity": _weekly(full_hold.equity),
                  "tradable_equity": trad.get("equity", [])}
        self._store(record, frame, curves)
        offer = self.split_offer(px) if len(build) < MIN_BUILD else None
        return clean({**_show(record), **curves, "split_offer": offer, "resolved": inst.note})

    def _store(self, record: dict, frame: pd.DataFrame, curves: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        rid = record["id"]
        for sub in ("returns", "curves"):
            (self.root / sub).mkdir(exist_ok=True)
        frame.to_parquet(self.root / "returns" / f"{rid}.parquet")
        (self.root / "curves" / f"{rid}.json").write_text(json.dumps(clean(curves)))
        line = json.dumps(clean(record), allow_nan=False, separators=(",", ":"))
        with exclusive(self.root / "runs.lock"):
            with self.runs_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def _lines(self) -> list[dict]:
        if not self.runs_path.exists():
            return []
        out = []
        for line in self.runs_path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("id") and r.get("model") and r.get("symbol"):
                out.append(r)
        return out

    def _runs(self) -> list[dict]:
        return [r for r in self._lines() if r.get("kind") != ROBUST]

    def _robust_lines(self) -> list[dict]:
        return [r for r in self._lines() if r.get("kind") == ROBUST]

    def _count(self, sym: str, runs: list[dict], extra=()) -> tuple[SearchTrials, dict]:
        """The ledger's count, floored at the distinct (code, split) pairs the
        runs file holds for the instrument plus the search configurations its
        robustness runs recorded: a lost or restarted ledger must never
        deflate a run at fewer trials than the Lab itself ran. `sym` is the
        instrument id; rows stored under an older spelling count too."""
        t = self.ledger.trials(sym)
        seen = {(r["code_sha256"], r.get("split")) for r in runs
                if r.get("code_sha256") and sym in instrument_ids(r["symbol"])} | set(extra)
        for r in self._robust_lines():
            for k, fps in (r.get("trial_fps") or {}).items():
                if sym in instrument_ids(k):
                    seen |= set(fps or [])
        info = {"n": t.n_trials, "source": t.source, "spread_used": t.sharpe_std or 1.0,
                "ledger_n": t.n_trials, "runs_n": len(seen), "set_by": "ledger"}
        if len(seen) <= t.n_trials:
            return t, info
        src = (f"{len(seen)} distinct model versions and searched settings run on {label(sym)} in "
               f"the Lab's runs file; the ledger has fewer ({t.source})")
        info.update(n=len(seen), source=src, set_by="runs")
        return SearchTrials(n_trials=len(seen), sharpe_std=t.sharpe_std, source=src), info

    def _returns(self, rid: str) -> pd.DataFrame | None:
        p = self.root / "returns" / f"{rid}.parquet"
        try:
            return pd.read_parquet(p) if p.exists() else None
        except Exception:
            return None

    def _curves(self, rid: str) -> dict:
        try:
            return json.loads((self.root / "curves" / f"{rid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {k: [] for k in CURVES}

    def curves(self, rid: str) -> dict:
        """One run's weekly equity and hold curves, so the board can leave them out,
        with what the lean board row drops: the regime table, the cost table
        period by period and the tradable's own cost table."""
        if not isinstance(rid, str) or not RUN_ID.fullmatch(rid):
            raise UnknownRun(f"no run with id {rid!r}")
        r = next((r for r in self._runs() if r["id"] == rid), None)
        p = self.root / "curves" / f"{rid}.json"
        if r is None or not p.exists():
            raise UnknownRun(f"no run with id {rid!r}")
        keep = ("id", "model", "symbol", "split", "data", "market", "currency", "periods_per_year",
                "costs", "tradable", "regimes")
        return clean({**_show({k: r.get(k) for k in keep}), **self._curves(rid)})

    def board(self, curves: bool = False) -> dict:
        """One row per model and instrument, the latest run under any spelling;
        `symbols` is keyed by the spelling the rows show."""
        runs = self._runs()
        latest: dict[tuple[str, str], dict] = {}
        for r in runs:
            latest[(r["model"], _iid(r["symbol"]))] = _lean(_show(r))

        rows, frames = [], {}
        trials = {s: self._count(s, runs) for s in sorted({s for _, s in latest})}
        for (model, sym), r in latest.items():
            now, f = self._judge(r, *trials[sym], resolve(sym).periods_per_year)
            if f is not None:
                frames[(model, sym)] = f
            rows.append(clean({**r, **(self._curves(r["id"]) if curves else {}),
                               "dsr_at_run": r.get("dsr"), "trials_at_run": r.get("trials"),
                               "verdict_at_run": r.get("verdict"), **now}))
        rows = board_order(rows)

        symbols = {}
        for sym, (t, tinfo) in trials.items():
            inst = resolve(sym)
            mine = [r for r in rows if r["instrument"] == sym]
            srs = [r["test_sharpe"] for r in mine if r.get("test_sharpe") is not None]
            fs = [frames[(r["model"], sym)] for r in mine if (r["model"], sym) in frames]
            n_eff, rho = sb.effective_trials([f["ret"] for f in fs]) if fs else (None, None)
            best, best_note = None, None
            if fs:
                try:
                    best = sb.best_of_n_permutation([f["pos"] for f in fs], [f["bar"] for f in fs],
                                                    n_permutations=500, seed=0,
                                                    periods=inst.periods_per_year)
                except ValueError as exc:
                    best_note = str(exc)
            symbols[inst.label()] = {
                "instrument": sym, "currency": inst.currency,
                "periods_per_year": inst.periods_per_year,
                "trials": {k: tinfo[k] for k in ("n", "source", "ledger_n", "runs_n", "set_by")},
                "measured_spread": float(np.std(srs, ddof=1)) if len(srs) > 1 else None,
                "spread_used": t.sharpe_std or 1.0,
                "n_eff": n_eff, "mean_corr": rho, "models": len(mine),
                "best_of_n": best, "best_of_n_note": best_note,
            }

        models: dict[str, dict] = {}
        for r in runs:
            ts = pd.Timestamp(r["ts"])
            g = models.setdefault(r["model"], {"first": ts, "last": ts, "params": 0})
            g["first"], g["last"] = min(g["first"], ts), max(g["last"], ts)
            g["params"] = r.get("params", g["params"])
        gauges = {
            "backtests": _gauge(len(runs), 30, 70),
            "models": {k: {"params": _gauge(g["params"], 10, 20),
                           "hours": _gauge((g["last"] - g["first"]).total_seconds() / 3600, 8, 16)}
                       for k, g in sorted(models.items())},
        }
        return clean({"rows": rows, "symbols": symbols, "gauges": gauges})

    def _judge(self, r: dict, t: SearchTrials, tinfo: dict,
               periods: int = 252) -> tuple[dict, pd.DataFrame | None]:
        """A saved run deflated at today's trial count, and its returns frame
        (None when there are none to deflate)."""
        now = {"dsr": None, "expected_max_sharpe": None, "passes": False, "trials": tinfo,
               "verdict": "no saved returns to deflate"}
        f, p = self._returns(r["id"]), r.get("p_timing")
        if f is None or len(f) < 20 or p is None:
            return now, None
        v = Validation(
            permutation=PermutationResult(r.get("timing_sharpe") or 0.0, np.empty(0),
                                          float(p), r.get("n_permutations", 1000), 20),
            deflation=deflated_sharpe(f["ret"], n_trials=t.n_trials, trial_sharpe_std=t.sharpe_std,
                                      periods=periods),
            trials=t)
        now.update(dsr=v.deflation.deflated, expected_max_sharpe=v.deflation.expected_max_sharpe,
                   passes=v.passes, verdict=v.verdict())
        return now, f

    def trial_counts(self, symbols) -> dict:
        runs = self._runs()
        out = {}
        for s in symbols:
            inst = self.instrument(s)
            info = self._count(inst.id, runs)[1]
            out[inst.label()] = {"instrument": inst.id, **{k: info[k] for k in
                                                           ("n", "source", "ledger_n", "runs_n",
                                                            "set_by")}}
        return out

    @staticmethod
    def _axes(declared: list[dict], x, y) -> tuple:
        names = [d["name"] for d in declared]
        for v in (x, y):
            if v is not None and v not in names:
                raise ValueError(f"'{v}' is not a declared setting; declared: "
                                 f"{', '.join(names) or 'none'}")
        if x is not None and x == y:
            raise ValueError("the map needs two different settings")
        if len(names) < 2:
            noun = "setting" if len(names) == 1 else "settings"
            return None, None, {}, (f"the model declares {len(names)} {noun}; the map needs two "
                                    "('# setting: name = 200 range 100..300 step 25')")
        x = x or next(n for n in names if n != y)
        y = y or next(n for n in names if n != x)
        held = {d["name"]: d["default"] for d in declared if d["name"] not in (x, y)}
        note = None
        if held:
            note = (f"the map searches {x} and {y}; "
                    + ", ".join(f"{k} is held at {v}" for k, v in held.items())
                    + " (its default)")
        return x, y, held, note

    def robustness(self, name: str, symbol: str, x: str | None = None, y: str | None = None,
                   split: str = DEFAULT_SPLIT, cross: str | None = None,
                   costs: str = costing.DEFAULT_PRESET, cost_settings: dict | None = None) -> dict:
        """The model judged on more than one history and one setting.

        All searching (the map, jitter, the walk-forward windows' in-sample
        picks) chooses on build-period numbers only; the test period is
        shown, never searched. The search is recorded in the ledger before
        the stage-1 run on the same symbol, so that run's deflated Sharpe
        pays for it. Results go to robust/<id>.json and one lean line in
        runs.jsonl, which the board ignores. The cross-check runs the same
        model on `cross`, the user's pick, else on the instrument's peer.
        """
        t_all = time.perf_counter()
        code = self._code(name)
        self.bars_for(name, code, "1d")
        cut = pd.Timestamp(split)
        declared = declared_settings(code)
        x, y, held, map_note = self._axes(declared, x, y)
        inst, px, note, sig, test = self._prepare(name, code, symbol, cut)
        model = costing.model_for(inst, costs, cost_settings)
        sym, ppy, cfg = inst.id, inst.periods_per_year, _cfg(inst, model)
        charges = model.charges(px.index, px["close"].to_numpy())
        cost = rb.COST if charges is None else charges
        build = px[px.index < cut]
        if len(build) < MIN_BUILD:
            offer = self.split_offer(px)
            raise ShortBuild(f"{inst.label()}: only {len(build)} days before {cut.date()}; the "
                             f"search needs {MIN_BUILD} days to build on"
                             + (f". Split at {offer} (60% of the history) leaves enough; a new "
                                "split is a new trial" if offer else ""), offer)
        other = cross if cross is not None and str(cross).strip() else inst.peer
        cross_prep, cross_err = None, None
        if other is None:
            cross_err = f"{inst.label()} has no peer to cross-check against; pick a symbol"
        else:
            if self.instrument(other).id == sym:
                raise ValueError(f"the cross-check must be another instrument than {inst.label()}")
            try:
                cross_prep = self._prepare(name, code, other, cut)
            except ValueError as exc:
                cross_err = str(exc)
        other = label(self.instrument(other).id) if other else "the cross-check"

        sha, split_s = _sha(code), str(cut.date())
        base = {"model": name, "code": sha, "symbol": legacy_name(sym),
                **_cost_key(model, cost_settings)}
        secs: dict[str, float] = {}
        added = {"before": self.ledger.count(sym)}
        last = added["before"]
        fps: list[str] = []

        def record(kind, items):
            nonlocal last
            fps.extend(fingerprint(c) for c, _ in items)
            n = self.ledger.record_many(sym, items) if items else last
            added[kind], last = n - last, n

        def timed(key, fn, *a, **k):
            t0 = time.perf_counter()
            out = fn(*a, **k)
            secs[key] = time.perf_counter() - t0
            return out

        grid = plateaus = pbo = wf = None
        shared = rb.Signals(code, px)
        if x:
            g = timed("grid", rb.grid, build, test, code, x, y, held, periods=ppy, cache=shared,
                      cost=cost)
            ts = np.ravel(g["test_sharpe"])
            record("grid", [({**base, "kind": "lab-grid", "split": split_s, "settings": t["settings"]},
                             ts[k]) for k, t in enumerate(g["trials"])])
            plateaus = {k: {**rb.plateau(g["build_sharpe"], g[k]["i"], g[k]["j"]),
                            "settings": g[k]["settings"]} for k in ("peak", "default")}
            pbo = timed("pbo", rb.pbo_cscv, g["returns_build"])
            grid = {k: v for k, v in g.items() if k not in ("returns_build", "trials")}
            t0 = time.perf_counter()
            roll = rb.walk_forward(px, code, x, y, held, WF_IS_YEARS, WF_OOS_MONTHS, split=split_s,
                                   periods=ppy, cache=shared, cost=cost)
            anch = rb.walk_forward(px, code, x, y, held, (WF_DEFAULT[0],), (WF_DEFAULT[1],),
                                   anchored=True, split=split_s, periods=ppy, cache=shared,
                                   cost=cost)
            secs["walk_forward"] = time.perf_counter() - t0
            ranges = {x: g["xs"], y: g["ys"]}
            record("walk_forward", [
                ({**base, "kind": "lab-wf", "is_years": c["is_years"], "oos_months": c["oos_months"],
                  "anchored": w["anchored"], "x": x, "y": y, "ranges": ranges, "held": held},
                 c["oos_sharpe"])
                for w in (roll, anch) for c in w["cluster"] if c["windows"]])
            wf = {k: self._wf_view(w) for k, w in (("rolling", roll), ("anchored", anch))}
        else:
            added["grid"] = added["walk_forward"] = 0

        jit = None
        if declared:
            j = timed("jitter", rb.jitter, build, test, code, {}, JITTER_PCT, JITTER_N,
                      periods=ppy, cache=shared, cost=cost)
            record("jitter", [({**base, "kind": "lab-jitter", "split": split_s,
                                "settings": d["settings"]}, d["test_sharpe"]) for d in j["draws"]])
            jit = {k: v for k, v in j.items() if k != "trials"}
        else:
            added["jitter"] = 0

        t0 = time.perf_counter()
        run = self._run_one(name, code, inst, px, note, sig, test, cut, model, cost_settings)
        secs["run"] = time.perf_counter() - t0
        added["run"] = self.ledger.count(sym) - last
        added["after"] = last + added["run"]

        t0 = time.perf_counter()
        bt = run_backtest(test, sig.loc[test.index], cfg)
        mc = rb.trade_monte_carlo(bt.trades)
        rand = rb.random_entry(test, bt.positions, periods=ppy,
                               cost=rb._cut(cost, len(build), len(px)))
        secs["trade_mc_random_entry"] = time.perf_counter() - t0

        cross, cross_added = None, None
        if cross_prep is not None:
            t0 = time.perf_counter()
            cid = cross_prep[0].id
            before = self.ledger.count(cid)
            c = self._run_one(name, code, *cross_prep, cut,
                              costing.model_for(cross_prep[0], costs, cost_settings), cost_settings)
            n = self.ledger.count(cid)
            cross_added = {"before": before, "run": n - before, "after": n}
            cross = {"symbol": cid, **{k: c.get(k) for k in SUMMARY}}
            secs["cross"] = time.perf_counter() - t0

        if pbo and pbo.get("logits"):
            pbo["logits"] = [round(v, 4) for v in pbo["logits"]]
        if rand.get("null_sharpes"):
            rand["null_sharpes"] = [round(v, 4) for v in rand["null_sharpes"]]
        why = (map_note if not x else None, None if declared else
               "the model declares 0 settings, so there is nothing to nudge")
        steps = self._funnel(sb.hypothesis(code), inst.label(), run, plateaus, pbo, wf, rand, jit,
                             cross and {**cross, "symbol": label(cross["symbol"])}, why,
                             cross_err or f"{other} not run", _label_or(other))
        out, survived, verdict = self._read_funnel(steps)
        secs["total"] = time.perf_counter() - t_all
        ts_now = self._now()
        rid = f"{ts_now:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        result = clean({
            "id": rid, "ts": ts_now.isoformat(timespec="seconds"), "kind": ROBUST,
            "model": name, "symbol": sym, "market": inst.market, "currency": inst.currency,
            "resolved": inst.note, "costs": run.get("costs"), "tradable": run.get("tradable"),
            "regimes": run.get("regimes"), "periods_per_year": ppy, "code_sha256": sha, "split": split_s,
            "hypothesis": sb.hypothesis(code), "data": run["data"],
            "settings": [{k: d[k] for k in SETTING_KEYS} for d in declared],
            "x": x, "y": y, "held": held, "map_note": map_note,
            "run": {"symbol": sym, **{k: run.get(k) for k in SUMMARY}},
            "grid": grid, "plateau": plateaus, "pbo": pbo, "walk_forward": wf,
            "trade_mc": mc, "random_entry": rand, "jitter": jit, "cross": cross,
            "cross_note": cross_err, "funnel": out, "survived": survived, "verdict": verdict,
            "trials_added": {sym: added, **({cross["symbol"]: cross_added} if cross else {})},
            "seconds": secs,
        })
        self._store_robust(result, {sym: sorted(set(fps))})
        return self._judge_robust(result)

    @staticmethod
    def _wf_view(w: dict) -> dict:
        d = w["default"]
        if d is not None:
            d = {**{k: v for k, v in d.items() if k != "hold"}, "equity": _weekly(d["equity"]),
                 "hold_equity": _weekly(d["hold"])}
        return {"anchored": w["anchored"], "split": w["split"], "held": w["held"],
                "cluster": w["cluster"], "default": d, "n_backtests": w["n_backtests"]}

    @staticmethod
    def _read_funnel(steps: list) -> tuple[list, int, str]:
        out = rb.funnel(steps)
        survived = sum(f["survives"] for f in out)
        stop = next((f["step"] for f in out if not f["survives"]), None)
        verdict = (f"survives all {len(out)} checks" if stop is None else
                   f"survives {survived} of {len(out)} checks; stops at '{stop}'")
        return out, survived, verdict

    @staticmethod
    def _funnel(hyp, sym, run, plateaus, pbo, wf, rand, jit, cross, whys, cross_why,
                xsym=None) -> list:
        why, why_jitter = whys
        def na(reason):
            return f"not measured: {reason}; an unmeasured check does not pass"

        def num(v, f="{:.2f}"):
            return "n/a" if v is None else f.format(v)

        steps = [("written hypothesis", True, hyp)]
        ts, hs = run.get("test_sharpe"), run.get("hold_sharpe")
        steps.append(("test Sharpe beats holding", None if ts is None or hs is None else ts > hs,
                      f"test Sharpe {num(ts)} against {num(hs)} for buy-and-hold"))
        dsr, n = run.get("dsr"), (run.get("trials") or {}).get("n")
        steps.append(("deflated Sharpe > 0.95", None if dsr is None else dsr > DSR_BAR,
                      f"DSR {num(dsr)} at {n} trials on {sym}, this search included"))
        p = run.get("p_timing")
        steps.append(("timing p < 0.05", None if p is None else p < 0.05,
                      f"block-permutation p = {num(p, '{:.3f}')}"))
        if plateaus is None:
            steps.append(("not an isolated peak", None, na(why)))
        else:
            d, k = plateaus["default"], plateaus["peak"]
            fmt = lambda s: ", ".join(f"{a}={b}" for a, b in s.items())  # noqa: E731
            steps.append(("not an isolated peak", not d["isolated"],
                          f"as written ({fmt(d['settings'])}): {d['verdict']}. Build peak "
                          f"({fmt(k['settings'])}): {k['verdict']}"))
        pb = f"PBO < {rb.PBO_PASS:g}"
        if pbo is None:
            steps.append((pb, None, na(why)))
        elif pbo["pbo"] is None:
            steps.append((pb, None, na(pbo["reason"])))
        else:
            steps.append((pb, pbo["pbo"] < rb.PBO_PASS, pbo["verdict"]))
        if wf is None:
            steps.append(("walk-forward efficiency >= 0.5", None, na(why)))
        else:
            d = wf["rolling"]["default"]
            if d is None:
                steps.append(("walk-forward efficiency >= 0.5", None,
                              na("the history is too short for a 3-year / 12-month walk-forward")))
            elif d["wfe"] is None:
                steps.append(("walk-forward efficiency >= 0.5", None,
                              na("the in-sample picks did not make money, so there is no "
                                 "efficiency to measure")))
            else:
                steps.append(("walk-forward efficiency >= 0.5", d["wfe"] >= 0.5,
                              f"3y in-sample / 12m out: out-of-sample keeps {d['wfe']:.0%} of the "
                              f"in-sample return over {len(d['windows'])} windows"))
        if rand.get("p") is None:
            steps.append(("random entries p < 0.05", None, na(rand.get("reason", "no entries"))))
        else:
            steps.append(("random entries p < 0.05", rand["p"] < 0.05, rand["verdict"]))
        jt = "jitter keeps test Sharpe positive"
        k = None if jit is None else jit.get("distinct", jit["n"])
        if jit is None:
            steps.append((jt, None, na(why_jitter)))
        elif k < JITTER_MIN:
            steps.append((jt, None, na(f"could not perturb: settings too coarse; {jit['n']} draws "
                                       f"gave {k} distinct versions, the check needs {JITTER_MIN}")))
        else:
            t = jit["test"]
            steps.append((jt, t["share_positive"] > 0.5,
                          f"{t['share_positive']:.0%} of {k} distinct versions nudged by up to "
                          f"{jit['pct']:.0%} (at least one unit) are positive on test (median "
                          f"{t['median']:.2f}, min {t['min']:.2f})"))
        xs = (cross or {}).get("symbol") or xsym
        cx = "positive test Sharpe on the cross-check" + (f" ({xs})" if xs else "")
        if cross is None:
            steps.append((cx, None, na(cross_why)))
        else:
            cs = cross.get("test_sharpe")
            steps.append((cx, None if cs is None else cs > 0,
                          f"{cross['symbol']} test Sharpe {num(cs)} (needs > 0); its own gate there "
                          f"{'PASS' if cross.get('passes') else 'FAIL'}: DSR {num(cross.get('dsr'))} "
                          f"at {(cross.get('trials') or {}).get('n')} trials, timing p "
                          f"{num(cross.get('p_timing'), '{:.3f}')}"))
        return steps

    def _store_robust(self, result: dict, fps: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root / "robust").mkdir(exist_ok=True)
        rid = result["id"]
        tmp = self.root / "robust" / f"{rid}.tmp"
        tmp.write_text(json.dumps(result, allow_nan=False))
        tmp.replace(self.root / "robust" / f"{rid}.json")
        line = {k: result[k] for k in ("id", "ts", "kind", "model", "symbol", "code_sha256",
                                       "split", "x", "y", "survived", "verdict")}
        line["trial_fps"] = fps
        with exclusive(self.root / "runs.lock"):
            with self.runs_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, separators=(",", ":")) + "\n")

    def robustness_latest(self, name: str, symbol: str) -> dict:
        sym = str(symbol).strip().upper()
        if not isinstance(name, str) or not NAME.fullmatch(name) or not SYMBOL.fullmatch(sym):
            raise UnknownRun(f"no robustness run for {name!r} on {symbol!r}")
        try:
            sym = self.instrument(sym).id
        except ValueError as exc:
            raise UnknownRun(f"no robustness run for {name!r} on {symbol!r}") from exc
        for r in reversed(self._robust_lines()):
            if r["model"] == name and _iid(r["symbol"]) == sym and RUN_ID.fullmatch(str(r["id"])):
                try:
                    saved = json.loads((self.root / "robust" / f"{r['id']}.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                return self._judge_robust(saved)
        raise UnknownRun(f"no robustness run for {name} on {label(sym)}")

    def _judge_robust(self, saved: dict) -> dict:
        """A saved robustness run with its DSR steps, PBO reading and verdict
        rebuilt at today's trial count and today's rules, as the board does;
        the run-time values stay as *_at_run. A funnel frozen at the N it ran
        at would keep a pass the board has since taken away. Saved under the
        instrument id (older files: a spelling), shown by its label."""
        runs = self._runs()

        def shown(summary):
            return _show(summary) if summary and summary.get("symbol") else summary

        def now(summary, sym):
            if not summary:
                return summary
            same = [r for r in runs if r["model"] == saved["model"]
                    and _iid(r["symbol"]) == sym
                    and r.get("code_sha256") == saved["code_sha256"]
                    and r.get("split") == saved["split"]]
            r = same[-1] if same else next((r for r in runs if r["id"] == summary.get("id")), None)
            if r is None:
                return shown(summary)
            judged, _ = self._judge(r, *self._count(sym, runs), resolve(sym).periods_per_year)
            r = {**r, **judged}
            return clean({"symbol": label(sym), "instrument": sym,
                          **{k: r.get(k) for k in SUMMARY}})

        sym = _iid(saved["symbol"])
        run = now(saved["run"], sym)
        cross = now(saved.get("cross"), _iid((saved.get("cross") or {}).get("symbol") or "-"))
        pbo = saved.get("pbo")
        if pbo and pbo.get("pbo") is not None:
            pbo = {**pbo, "verdict": rb.pbo_verdict(pbo["pbo"])}
        peer = resolve(sym).peer
        other = label(peer) if peer else "the cross-check"
        whys = (saved.get("map_note") if not saved.get("x") else None,
                None if saved.get("settings") else
                "the model declares 0 settings, so there is nothing to nudge")
        steps = self._funnel(saved.get("hypothesis"), label(sym), run, saved.get("plateau"), pbo,
                             saved.get("walk_forward"), saved["random_entry"], saved.get("jitter"),
                             cross, whys, saved.get("cross_note") or f"{other} not run",
                             _label_or((saved.get("cross") or {}).get("symbol") or peer))
        out, survived, verdict = self._read_funnel(steps)
        added = {label(_iid(k)): v for k, v in (saved.get("trials_added") or {}).items()}
        return {**saved, **{f"{k}_at_run": saved.get(k) for k in ("funnel", "survived", "verdict")},
                "run_at_run": shown(saved.get("run")), "cross_at_run": shown(saved.get("cross")),
                "symbol": label(sym), "instrument": sym, "trials_added": added,
                "run": run, "cross": cross, "pbo": pbo, "funnel": out, "survived": survived,
                "verdict": verdict}
