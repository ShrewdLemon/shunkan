"""The intraday Lab: written-down models on minute bars, judged by the Lab's gate.

A daily model trades at the next close; an intraday one lives inside a
session, so the session itself has to be a fact, not a guess: its hours come
from the dated rules registry (rows keyed `session:<market>`), its trading
days from the market's calendar, and a bar outside them is dropped and
counted, never shifted. Fills are pessimistic: a signal at a bar's close
fills at the next bar's open; a stop and a target inside one bar take the
stop; a bar that opens through a level fills at that open. Positions are
flat at each session's last bar unless the model says `# overnight: yes`.

Every run and every searched cell is a trial in the same ledger as the daily
Lab, under the instrument id, tagged `family: intraday`: an intraday search
deflates a daily model on the same instrument and the other way round. The
timing test moves whole sessions and starts each session's exposure at a
random minute, so a rule that only picks a time of day is tested against the
same exposure at other times of day. Sharpe is annualised at sessions a year
x bars a session.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from shunkan._lock import exclusive
from shunkan.backtest import robustness as rb
from shunkan.backtest import scoreboard as sb
from shunkan.backtest.result import BacktestResult, Trade
from shunkan.backtest.validate import (PermutationResult, Validation, deflated_sharpe, sharpe)
from shunkan.data.provider import SyntheticProvider
from shunkan.lab import costing
from shunkan.lab.lab import (DSR_BAR, NAME, ShortBuild, _cost_key, _sha, clean)
from shunkan.markets import Instrument, front_future_name, label, legacy_name
from shunkan.markets import rules
from shunkan.script import run_script
from shunkan.script.engine import Memo
from shunkan.script import settings as declared_settings

FAMILY = "intraday"
KIND = "lab-intraday"
BARS = {"1m": 1, "5m": 5, "15m": 15, "30m": 30}
DEFAULT_BARS = "1m"
DEFAULT_SPLIT = "2025-01-01"
OFFER_AT = 0.6
MIN_TEST_SESSIONS = 20
MIN_BUILD_SESSIONS = 20
MIN_SEARCH_SESSIONS = 60
THIN = 0.5
N_PERM = 1000
TOD_MINUTES = 15
WF_IS, WF_OOS = (60, 120), (20,)
FLAT_SIDE = 0.001
INDEX_1M = ("ext", "upstox", "index_1m")
REGISTRY_EXTRA = {"CRYPTO": "crypto"}
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

EXAMPLES = {
    "intraday_hour": (
        "# hypothesis: The index drifts up between 10:00 and 11:00 more than at other times, so "
        "holding only that hour earns more per unit of risk than holding the whole session\n"
        "# bars: 1m\n"
        "# window: 10:00-10:05\n"
        "# flat_after: 11:00\n"
        "long_when(close > 0)\n"),
    "intraday_push": (
        "# hypothesis: A rise of more than 0.3% over the last minutes keeps going for half an "
        "hour, so buying it with a tight stop earns more per unit of risk than holding the session\n"
        "# setting: look = 20 range 10..60 step 10\n"
        "# setting: stop_pct = 0.3 range 0.1..0.6 step 0.1\n"
        "# bars: 1m\n"
        "# skip_first: 15\n"
        "# skip_last: 30\n"
        "# stop: stop_pct\n"
        "# time_stop: 30\n"
        "pushed = highest(change(close, look), 30) > 0.003\n"
        "long_when(pushed)\n"
        "exit_when(not pushed)\n"),
}


class NoMinuteBars(ValueError):
    pass


# -- sessions from the rules registry -----------------------------------------------------------


def _registry(market: str) -> str | None:
    return rules.registry(market) or REGISTRY_EXTRA.get(str(market).upper())


def session_rule(market: str, day) -> dict | None:
    """The session row in force on `day` for a market (latest `session:<market>`
    row dated on or before it), or None when the registry has none."""
    name = _registry(market)
    if name is None:
        return None
    d = pd.Timestamp(day).date()
    hits = [r for r in rules._series(name).get(f"session:{str(market).upper()}", ())
            if date.fromisoformat(r["effective_from"]) <= d and "not implemented" not in r["flags"]]
    return hits[-1] if hits else None


def _hm(text: str) -> int:
    h, m = str(text).split(":")
    return int(h) * 60 + int(m)


def session(market: str, day) -> dict:
    """One day's session as the Lab trades it: open and close in local
    minutes, the row behind them, and why the market was shut (None when
    open). Days the calendar does not cover are traded on the row's hours
    and say so."""
    r = session_rule(market, day)
    d = pd.Timestamp(day).date()
    if r is None:
        return {"market": market, "date": str(d), "open": None, "close": None, "tz": None,
                "row": None, "closed": None,
                "note": f"no session rule for {market} on {d} in the rules registry"}
    shut = None
    if "weekdays" in r:
        shut = None if d.weekday() in r["weekdays"] else "weekend"
    else:
        shut = rules.closed(market, d)
    covered = "weekdays" in r or rules.covers(market, d)
    out = {"market": market, "date": str(d), "open": r["open"], "close": r["close"], "tz": r["tz"],
           "row": r["id"], "closed": shut, "verified": r.get("verified"),
           "auction": r.get("auction"), "expiry_close": r.get("expiry_close"),
           "note": None if covered else f"{d} is outside {market}'s holiday calendar; "
                                        "holidays are not known there"}
    return out


def bars_per_session(market: str, day, minutes: int = 1) -> int:
    """Bars resample() builds in one full session: a partial last bar counts."""
    s = session(market, day)
    if s["open"] is None:
        raise ValueError(s["note"])
    return -(-(_hm(s["close"]) - _hm(s["open"])) // minutes)


def periods_per_year(inst: Instrument, minutes: int = 1, day=None) -> int:
    """Sessions a year (the market's bars a year on daily data) x bars a session."""
    return inst.periods_per_year * bars_per_session(inst.market, day or date.today(), minutes)


# -- minute bars --------------------------------------------------------------------------------


def _store_root(lab) -> Path:
    """The store the Lab's archive sits in; when it holds no minute bars (the
    offline app's throwaway store), the app's own store, whose minute bars
    are real either way."""
    root = Path(lab.archive.root).parent
    if any((root / p).exists() for p in ("bars1m", INDEX_1M[0])):
        return root
    from shunkan.store.store import STORE_DIR

    return Path(STORE_DIR)


def _index_file(root: Path, inst: Instrument) -> Path | None:
    if inst.market not in ("NSE", "BSE") or inst.kind != "index":
        return None
    p = root.joinpath(*INDEX_1M, f"{inst.code}.parquet")
    return p if p.exists() else None


def _tick_name(inst: Instrument) -> str | None:
    """The tick store folder holding this instrument's own prints: a future
    reads its front future's tape, never its underlying's."""
    if inst.market not in ("NSE", "BSE", "NFO", "BFO"):
        return None
    return front_future_name(inst.code) if inst.kind == "future" else inst.code


def _read_index(p: Path, tz: str) -> pd.DataFrame:
    df = pd.read_parquet(p, columns=["time", "open", "high", "low", "close", "volume"])
    idx = pd.DatetimeIndex(pd.to_datetime(df["time"]))
    idx = idx.tz_localize(tz) if idx.tz is None else idx.tz_convert(tz)
    return df.drop(columns="time").set_index(idx)


def _read_ticks(d: Path, tz: str) -> pd.DataFrame | None:
    frames = []
    for f in sorted(d.glob("*.parquet")):
        try:
            frames.append(pd.read_parquet(f, columns=["minute", "open", "high", "low", "close", "volume"]))
        except Exception:
            continue
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    idx = pd.DatetimeIndex(pd.to_datetime(df["minute"].astype("int64") * 60, unit="s", utc=True))
    return df.drop(columns="minute").set_index(idx.tz_convert(tz))


def _clean_bars(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=str.lower).reindex(columns=["open", "high", "low", "close", "volume"])
    df = df.astype(float)
    df = df[np.isfinite(df["close"]) & (df["close"] > 0)].copy()
    for k in ("open", "high", "low"):
        df[k] = df[k].where(df[k] > 0)
    df["open"] = df["open"].fillna(df["close"])
    df["high"] = df[["high", "open", "close"]].max(axis=1)
    df["low"] = df[["low", "open", "close"]].min(axis=1)
    df["volume"] = df["volume"].fillna(0.0)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df.index.name = None
    return df


def load_minutes(lab, inst: Instrument) -> tuple[pd.DataFrame, dict]:
    """Every minute bar the app holds for an instrument, in exchange time,
    with where each session came from. Stored index bars (Upstox 1-minute
    files) win a session over tick-built bars; the provider's short intraday
    window (Yahoo: about the last 7 days) is used only when nothing is
    stored, and is labelled as such and not kept."""
    r = session_rule(inst.market, date.today())
    if r is None:
        raise NoMinuteBars(f"{inst.id}: no session rule for {inst.market} in the rules registry, "
                           "so its minute bars cannot be read as sessions")
    tz = r["tz"]
    root = _store_root(lab)
    parts: list[tuple[str, pd.DataFrame]] = []
    p = _index_file(root, inst)
    if p is not None:
        parts.append((f"store: Upstox index 1-minute ({p.name})", _read_index(p, tz)))
    tick = _tick_name(inst)
    if tick is not None:
        d = root / "bars1m" / tick
        if d.is_dir():
            t = _read_ticks(d, tz)
            if t is not None and len(t):
                parts.append((f"store: tick-built 1-minute bars (bars1m/{tick})"
                              + ("; the front future as streamed, rolls not adjusted"
                                 if inst.kind == "future" else ""), t))
    if not parts and not isinstance(lab.provider, SyntheticProvider) and inst.yahoo:
        try:
            y = lab.provider.history(inst.id, period="7d", interval="1m")
        except Exception as exc:
            raise NoMinuteBars(f"{inst.id}: no stored minute bars and the provider's 1-minute "
                               f"window failed: {exc}") from exc
        if y is not None and len(y):
            idx = pd.DatetimeIndex(y.index)
            idx = idx.tz_localize("UTC") if idx.tz is None else idx
            parts.append(("Yahoo 1-minute (about the last 7 days only; not kept)",
                          y.set_index(idx.tz_convert(tz))))
    if not parts:
        why = "offline, so the provider was not asked" if isinstance(lab.provider, SyntheticProvider) \
            else "the provider gave none"
        own = f"; looked in bars1m/{tick}, its underlying's bars are not used" \
            if inst.kind == "future" and tick else ""
        raise NoMinuteBars(f"{inst.id}: no minute bars in the store ({why}{own})")
    taken: set = set()
    frames, sources = [], []
    for name, raw in parts:
        df = _clean_bars(raw)
        day = df.index.normalize()
        keep = ~day.isin(list(taken))
        df = df[keep]
        days = sorted(set(df.index.normalize()))
        taken |= set(days)
        if len(df):
            frames.append(df.assign(_src=len(sources)))
            sources.append({"source": name, "first": str(df.index[0]), "last": str(df.index[-1]),
                            "days": len(days), "bars": int(len(df))})
    df = pd.concat(frames).sort_index()
    df, info = _sessions(df, inst.market, tz)
    info["sources"] = sources
    info["tz"] = tz
    return df, info


def _sessions(df: pd.DataFrame, market: str, tz: str) -> tuple[pd.DataFrame, dict]:
    """Bars inside their day's session, the rest dropped and counted: bars on
    a day the market was shut, outside the session's hours, or on a day no
    session row covers."""
    local = df.index
    days = local.normalize().tz_localize(None)
    uniq = pd.DatetimeIndex(sorted(set(days)))
    info_d = {d: session(market, d) for d in uniq}
    o = np.array([_hm(info_d[d]["open"]) if info_d[d]["open"] else -1 for d in uniq])
    c = np.array([_hm(info_d[d]["close"]) if info_d[d]["close"] else -1 for d in uniq])
    shut = np.array([info_d[d]["closed"] is not None for d in uniq])
    norule = np.array([info_d[d]["open"] is None for d in uniq])
    pos = uniq.get_indexer(days)
    mod = local.hour * 60 + local.minute
    closed_bar = shut[pos] & ~norule[pos]
    nr = norule[pos]
    inside = (mod >= o[pos]) & (mod < c[pos])
    outside = ~closed_bar & ~nr & ~inside
    keep = ~closed_bar & ~nr & inside
    out = df[keep].copy()
    sd = out.index.normalize().tz_localize(None)
    out["_session"] = sd
    out["_mod"] = out.index.hour * 60 + out.index.minute
    sp = uniq.get_indexer(sd)
    out["_open"], out["_close"] = o[sp], c[sp]
    alo = np.array([_hm(info_d[d]["auction"].split("-")[0]) if info_d[d].get("auction") else -1
                    for d in uniq])
    ahi = np.array([_hm(info_d[d]["auction"].split("-")[1]) if info_d[d].get("auction") else -1
                    for d in uniq])
    m_ = out["_mod"].to_numpy()
    auction = (m_ >= alo[sp]) & (m_ < ahi[sp])
    counts = out.groupby("_session").size()
    expect = pd.Series({d: c[i] - o[i] for i, d in enumerate(uniq) if not shut[i] and not norule[i]})
    thin = [str(d.date()) for d, n in counts.items() if n < THIN * expect.get(d, 0)]
    short = []
    last_mod = out.groupby("_session")["_mod"].max()
    for d, m in last_mod.items():
        if m < c[uniq.get_loc(d)] - 30:
            short.append(str(d.date()))
    rows = sorted({info_d[d]["row"] for d in uniq if info_d[d]["row"]})
    shut_days = sorted({str(d.date()) for d, s in zip(uniq, shut) if s})
    info = {"sessions": int(counts.size), "bars": int(len(out)),
            "first": str(out.index[0]) if len(out) else None,
            "last": str(out.index[-1]) if len(out) else None,
            "dropped": {"closed_day": int(closed_bar.sum()), "outside_session": int(outside.sum()),
                        "no_session_rule": int(nr.sum())},
            "closed_days_with_bars": shut_days[:20], "closed_days_with_bars_n": len(shut_days),
            "thin_sessions": len(thin), "thin_examples": thin[:10],
            "short_sessions": len(short), "short_examples": short[:10],
            "auction_bars": int(auction.sum()), "session_rows": rows, "notes": []}
    beyond = sum(1 for d in uniq if info_d[d].get("note") and info_d[d]["open"])
    if beyond:
        info["notes"].append(f"{beyond} days outside the holiday calendar; their holidays are "
                             "not known")
    if shut_days:
        info["notes"].append(f"{len(shut_days)} days the calendar marks shut hold bars (special or "
                             "muhurat sessions, or stray ticks); their bars are dropped, not traded")
    if info["thin_sessions"]:
        info["notes"].append(f"{info['thin_sessions']} sessions hold under {THIN:.0%} of their "
                             "minutes; missing bars are not filled")
    if info["short_sessions"]:
        info["notes"].append(f"{info['short_sessions']} sessions end over 30 minutes before the "
                             "rule's close (an early close or missing bars); flat-by-close uses "
                             "each session's last bar")
    if info["auction_bars"]:
        info["notes"].append(f"{info['auction_bars']} bars fall in a closing-auction window "
                             "(prints there follow auction-bound constituents)")
    out["_auction"] = auction
    return out, info


def resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """k-minute bars inside each session, anchored at the session open; a
    bar never spans two sessions."""
    if minutes == 1:
        return df
    k = ((df["_mod"] - df["_open"]) // minutes).to_numpy()
    key = [df["_session"].to_numpy(), k]
    g = df.groupby(key, sort=True)
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum(),
                        "_session": g["_session"].first(), "_open": g["_open"].first(),
                        "_close": g["_close"].first(), "_auction": g["_auction"].any(),
                        "_src": g["_src"].first()})
    out["_mod"] = (out["_open"].to_numpy() + out.index.get_level_values(1).to_numpy() * minutes
                   ).astype(int)
    first_ts = pd.Series(df.index, index=df.index).groupby(key, sort=True).first()
    out.index = pd.DatetimeIndex(first_ts.to_numpy())
    return out


# -- the model's intraday rules -----------------------------------------------------------------


_DIRECTIVE = re.compile(r"^\s*#\s*(bars|window|skip_first|skip_last|weekdays|expiry|overnight|short|"
                        r"stop|target|trail|time_stop|flat_after)\s*:\s*(.*?)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Spec:
    bars: str | None = None
    window: tuple[int, int] | None = None
    skip_first: int = 0
    skip_last: int = 0
    weekdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
    expiry: str = "any"
    overnight: bool = False
    short: bool = False
    stop: float | None = None
    target: float | None = None
    trail: float | None = None
    time_stop: int | None = None
    flat_after: int | None = None
    lines: dict = field(default_factory=dict, compare=False)

    def as_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("bars", "skip_first", "skip_last", "expiry", "overnight",
                                           "short", "time_stop")}
        d["window"] = None if self.window is None else "-".join(_fmt(m) for m in self.window)
        d["flat_after"] = None if self.flat_after is None else _fmt(self.flat_after)
        d["weekdays"] = [WEEKDAYS[i] for i in self.weekdays]
        for k in ("stop", "target", "trail"):
            v = getattr(self, k)
            d[f"{k}_pct"] = None if v is None else round(v * 100, 6)
        return d


def _fmt(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def spec(code: str, overrides: dict | None = None) -> Spec:
    """The intraday rules a model writes down in its header, one per line:

        # bars: 5m              # 1m (default), 5m, 15m, 30m
        # window: 09:30-14:30   # entries only when the fill bar starts inside (exchange time)
        # skip_first: 15        # no entries in the first 15 minutes of a session
        # skip_last: 30         # nor in the last 30
        # weekdays: mon tue wed
        # expiry: only          # only | skip | any, from the dated expiry calendar
        # overnight: yes        # default: flat at each session's last bar
        # short: yes            # default long/flat
        # stop: 0.5             # percent from entry; or a declared setting's name
        # target: 1.0
        # trail: 0.3            # percent below the best price since entry
        # time_stop: 30         # minutes after entry
        # flat_after: 15:00     # exit at the first bar at or after this time

    A value naming a declared setting takes its value (overrides first), so
    a robustness map can search an exit."""
    vals = {s["name"]: s["default"] for s in declared_settings(code)}
    vals.update(overrides or {})
    out: dict = {}
    lines: dict = {}
    for no, raw in enumerate(code.splitlines(), start=1):
        m = _DIRECTIVE.match(raw)
        if not m:
            continue
        key, v = m.group(1).lower(), m.group(2).split("#")[0].strip()
        lines[key] = no
        if key in out:
            raise ValueError(f"line {no}: '# {key}:' is written twice")
        out[key] = _directive(key, v, vals, no)
    return Spec(**out, lines=lines)


def _num(v: str, vals: dict, no: int, key: str) -> float | None:
    v = v.strip().rstrip("%").strip()
    if v.lower() in ("off", "none", "no", ""):
        return None
    if v in vals:
        return float(vals[v])
    try:
        x = float(v)
    except ValueError:
        raise ValueError(f"line {no}: '# {key}: {v}' is neither a number nor a declared "
                         "setting") from None
    if not math.isfinite(x) or x < 0:
        raise ValueError(f"line {no}: '# {key}:' must be zero or more")
    return x


def _yes(v: str, no: int, key: str) -> bool:
    t = v.lower()
    if t in ("yes", "true", "on", "1"):
        return True
    if t in ("no", "false", "off", "0"):
        return False
    raise ValueError(f"line {no}: '# {key}:' takes yes or no")


def _directive(key: str, v: str, vals: dict, no: int):
    if key == "bars":
        if v.lower() not in BARS:
            raise ValueError(f"line {no}: bars {v!r}: one of {', '.join(BARS)}")
        return v.lower()
    if key in ("window",):
        a, _, b = v.partition("-")
        try:
            lo, hi = _hm(a.strip()), _hm(b.strip())
        except ValueError:
            raise ValueError(f"line {no}: window as HH:MM-HH:MM") from None
        if lo >= hi:
            raise ValueError(f"line {no}: window {v} runs backwards")
        return (lo, hi)
    if key == "flat_after":
        try:
            return _hm(v)
        except ValueError:
            raise ValueError(f"line {no}: flat_after as HH:MM") from None
    if key in ("skip_first", "skip_last", "time_stop"):
        x = _num(v, vals, no, key)
        return None if x is None and key == "time_stop" else int(round(x or 0))
    if key == "weekdays":
        days = [w[:3].lower() for w in re.split(r"[\s,]+", v) if w]
        bad = [d for d in days if d not in WEEKDAYS]
        if bad or not days:
            raise ValueError(f"line {no}: weekdays as mon tue ... (got {v!r})")
        return tuple(sorted({WEEKDAYS.index(d) for d in days}))
    if key == "expiry":
        t = v.lower()
        if t not in ("only", "skip", "any"):
            raise ValueError(f"line {no}: expiry: only, skip or any")
        return t
    if key in ("overnight", "short"):
        return _yes(v, no, key)
    x = _num(v, vals, no, key)
    return None if x is None or x == 0 else x / 100.0


# -- the simulator ------------------------------------------------------------------------------


@dataclass
class Sim:
    returns: np.ndarray
    gross: np.ndarray
    positions: np.ndarray
    trades: list
    reasons: dict
    points: np.ndarray | None = None
    gross_points: np.ndarray | None = None


def _expiry_days(inst: Instrument, sessions) -> np.ndarray | None:
    """Whether each session was an expiry day of the instrument's own
    contracts by the dated rules (weekly or monthly), None when the
    registry has no expiry rule for it."""
    if rules.registry(inst.market) is None:
        return None
    sym = inst.code
    if rules.first(inst.market, f"expiry:monthly:{sym}") is None and \
            rules.first(inst.market, f"expiry:weekly:{sym}") is None:
        return None
    out = []
    for d in sessions:
        day = pd.Timestamp(d).date()
        hit = False
        for cad in ("weekly", "monthly"):
            e, _ = rules.expected_expiry(inst.market, sym, cad, day)
            if e == day:
                hit = True
        out.append(hit)
    return np.array(out, dtype=bool)


def _entry_ok(px: pd.DataFrame, sp: Spec, expiry: np.ndarray | None) -> np.ndarray:
    mod = px["_mod"].to_numpy()
    ok = (mod >= px["_open"].to_numpy() + sp.skip_first) & \
         (mod < px["_close"].to_numpy() - sp.skip_last)
    if sp.window is not None:
        ok &= (mod >= sp.window[0]) & (mod < sp.window[1])
    if sp.flat_after is not None:
        ok &= mod < sp.flat_after
    wd = pd.DatetimeIndex(px["_session"]).day_of_week.to_numpy()
    ok &= np.isin(wd, sp.weekdays)
    if sp.expiry != "any":
        if expiry is None:
            raise ValueError("the model filters on expiry days, but the rules registry has no "
                             "expiry calendar for this instrument")
        sess = pd.DatetimeIndex(px["_session"])
        uniq = pd.DatetimeIndex(sorted(set(sess)))
        flag = expiry[uniq.get_indexer(sess)]
        ok &= flag if sp.expiry == "only" else ~flag
    return ok


def _costs(px: pd.DataFrame, model: costing.CostModel) -> tuple[np.ndarray, np.ndarray]:
    sess = pd.DatetimeIndex(px["_session"])
    uniq = pd.DatetimeIndex(sorted(set(sess)))
    close = px.groupby("_session")["close"].last().reindex(uniq).to_numpy()
    ch = model.charges(uniq, close)
    if ch is None:
        b = s = np.full(len(uniq), FLAT_SIDE)
    else:
        b, s = ch.buy, ch.sell
    k = uniq.get_indexer(sess)
    return np.asarray(b)[k], np.asarray(s)[k]


def simulate(px: pd.DataFrame, signal, sp: Spec, buy=None, sell=None,
             entry_ok: np.ndarray | None = None) -> Sim:
    """Positions, per-bar returns after costs and trades of one model on
    session bars. `signal` is the target per bar at its close (1 long, -1
    short, 0 flat); it fills at the next bar's open. Exits, earliest first:
    a bar opening through the stop or target (filled at that open); the stop,
    then the target, inside a bar (stop first when both are inside); the
    signal leaving (next open); the time stop or flat_after (that bar's
    open); the session's last bar (its close) unless overnight. After a stop,
    target or time exit the same signal run does not re-enter. `points` is
    the same P&L for one unit held, in price units after the same per-side
    rates, so a lot's money P&L needs no conversion back from returns."""
    n = len(px)
    o, h, lo_, c = (px[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    sid = np.unique(pd.DatetimeIndex(px["_session"]).asi8, return_inverse=True)[1]
    sess_end = np.flatnonzero(np.r_[sid[1:] != sid[:-1], True])
    mod = px["_mod"].to_numpy()
    ts = px.index.as_unit("s").asi8 // 60
    buy = np.zeros(n) if buy is None else buy
    sell = np.zeros(n) if sell is None else sell
    ok = np.ones(n, dtype=bool) if entry_ok is None else entry_ok
    want = np.sign(np.nan_to_num(np.asarray(signal, dtype=float)))
    if not sp.short:
        want = np.clip(want, 0.0, 1.0)
    ret, gross, pos = np.zeros(n), np.zeros(n), np.zeros(n)
    pts, gpts = np.zeros(n), np.zeros(n)
    trades, reasons = [], {}
    if n < 2:
        return Sim(ret, gross, pos, trades, reasons, pts, gpts)
    brk = np.r_[True, want[1:] != want[:-1]]
    if not sp.overnight:
        brk |= np.r_[True, sid[1:] != sid[:-1]]
    ep = np.cumsum(brk) - 1
    ep_start = np.flatnonzero(brk)
    change = np.r_[np.flatnonzero(want[1:] != want[:-1]) + 1, n]
    nxt = change[np.searchsorted(change, np.arange(n), side="right")]
    cand = np.flatnonzero(np.r_[False, want[:-1] != 0] & ok)
    if not sp.overnight and len(cand):
        cand = cand[sid[cand] == sid[cand - 1]]
    k_min, blocked = 1, -1
    while True:
        i = int(np.searchsorted(cand, k_min))
        if i >= len(cand):
            break
        k = int(cand[i])
        if ep[k - 1] <= blocked:
            if blocked + 1 >= len(ep_start):
                break
            k_min = max(k + 1, int(ep_start[blocked + 1]) + 1)
            continue
        d = want[k - 1]
        e = n - 1 if sp.overnight else int(sess_end[np.searchsorted(sess_end, k)])
        E = o[k]
        far = n + 1
        jsig = int(nxt[k - 1]) + 1
        jtime = far
        if sp.time_stop:
            j = k + int(np.searchsorted(ts[k:e + 1], ts[k] + sp.time_stop))
            jtime = j if j <= e else far
        jflat = far
        if sp.flat_after is not None:
            hit = np.flatnonzero((mod[k + 1:e + 1] >= sp.flat_after) & (sid[k + 1:e + 1] == sid[k]))
            jflat = k + 1 + int(hit[0]) if len(hit) else far
        jopen = min(jsig, jtime, jflat)
        lim = min(e, jopen - 1)
        H, L, O = h[k:lim + 1], lo_[k:lim + 1], o[k:lim + 1]
        m = len(H)
        fixed = np.full(m, -np.inf if d > 0 else np.inf)
        if sp.stop:
            fixed[:] = E * (1 - sp.stop) if d > 0 else E * (1 + sp.stop)
        stopl = fixed
        if sp.trail:
            if d > 0:
                stopl = np.maximum(fixed, np.maximum.accumulate(np.r_[E, H[:-1]]) * (1 - sp.trail))
            else:
                stopl = np.minimum(fixed, np.minimum.accumulate(np.r_[E, L[:-1]]) * (1 + sp.trail))
        later = np.r_[False, np.ones(m - 1, dtype=bool)]
        none = np.zeros(m, dtype=bool)
        if d > 0:
            gap_s, hit_s = later & (O <= stopl), L <= stopl
            tgt = E * (1 + sp.target) if sp.target else None
            gap_t, hit_t = (later & (O >= tgt), H >= tgt) if tgt else (none, none)
        else:
            gap_s, hit_s = later & (O >= stopl), H >= stopl
            tgt = E * (1 - sp.target) if sp.target else None
            gap_t, hit_t = (later & (O <= tgt), L <= tgt) if tgt else (none, none)
        any_ = gap_s | gap_t | hit_s | hit_t
        at_open = False
        if any_.any():
            t = int(np.argmax(any_))
            x = k + t
            trail_won = bool(sp.trail) and stopl[t] != fixed[t]
            if gap_s[t]:
                X, why = O[t], ("trail" if trail_won else "stop") + " (gap through)"
            elif gap_t[t]:
                X, why = O[t], "target (gap through)"
            elif hit_s[t]:
                X, why = stopl[t], "trail" if trail_won else "stop"
            else:
                X, why = tgt, "target"
        elif jopen <= e:
            x, X, at_open = jopen, o[jopen], True
            why = "signal" if jopen == jsig else "time stop" if jopen == jtime else "flat_after"
        else:
            x, X = e, c[e]
            why = "end of data" if sp.overnight else "session close"
        if at_open:
            held = c[k:x]
            lv = np.r_[E, held, X]
            pos[k:x] = d
        else:
            held = c[k:x + 1].copy()
            held[-1] = X
            lv = np.r_[E, held]
            pos[k:x + 1] = d
        r = lv[1:] / lv[:-1] - 1
        gross[k:x + 1] += d * r
        ret[k:x + 1] += d * r
        gpts[k:x + 1] += d * np.diff(lv)
        cin, cout = (buy[k], sell[x]) if d > 0 else (sell[k], buy[x])
        ret[k] -= cin
        ret[x] -= cout
        pts[k] -= cin * E
        pts[x] -= cout * X
        trades.append(Trade(px.index[k].to_pydatetime(), px.index[x].to_pydatetime(), int(d),
                            float(E), float(X), float(d * (X / E - 1) - cin - cout),
                            int(x - k + (0 if at_open else 1)), why))
        reasons[why] = reasons.get(why, 0) + 1
        if why == "signal":
            k_min, blocked = x, -1
        else:
            k_min, blocked = x + 1, int(ep[k - 1])
    return Sim(ret, gross, pos, trades, reasons, pts + gpts, gpts)


def session_hold(px: pd.DataFrame, buy=None, sell=None, overnight: bool = False) -> Sim:
    """The benchmark its label names: long from each session's first bar open
    to its last bar close (first open to last close when overnight), paying
    the run's per-side costs at both ends. Built directly, because simulate()
    never fills on a session's first bar and would skip the opening bar."""
    n = len(px)
    if n == 0:
        z = np.zeros(0)
        return Sim(z, z, z, [], {}, z, z)
    o, c = px["open"].to_numpy(float), px["close"].to_numpy(float)
    buy = np.zeros(n) if buy is None else np.asarray(buy, dtype=float)
    sell = np.zeros(n) if sell is None else np.asarray(sell, dtype=float)
    if overnight:
        starts, ends = np.array([0]), np.array([n - 1])
    else:
        sid = pd.DatetimeIndex(px["_session"]).asi8
        starts = np.flatnonzero(np.r_[True, sid[1:] != sid[:-1]])
        ends = np.r_[starts[1:] - 1, n - 1]
    gross = market_returns(px, overnight)
    prev = np.r_[o[0], c[:-1]]
    prev[starts] = o[starts]
    gpts = c - prev
    ret, pts = gross.copy(), gpts.copy()
    ret[starts] -= buy[starts]
    ret[ends] -= sell[ends]
    pts[starts] -= buy[starts] * o[starts]
    pts[ends] -= sell[ends] * c[ends]
    why = "end of data" if overnight else "session close"
    trades = [Trade(px.index[a].to_pydatetime(), px.index[b].to_pydatetime(), 1, float(o[a]),
                    float(c[b]), float(c[b] / o[a] - 1 - buy[a] - sell[b]), int(b - a + 1), why)
              for a, b in zip(starts, ends)]
    return Sim(ret, gross, np.ones(n), trades, {why: len(trades)}, pts, gpts)


def market_returns(px: pd.DataFrame, overnight: bool = False) -> np.ndarray:
    """Each bar's own return: close to close inside a session; a session's
    first bar from its open, or from the last close when positions carry."""
    c, o = px["close"].to_numpy(float), px["open"].to_numpy(float)
    sid = pd.DatetimeIndex(px["_session"]).asi8
    first = np.r_[True, sid[1:] != sid[:-1]]
    r = np.empty(len(c))
    r[0] = c[0] / o[0] - 1
    r[1:] = c[1:] / c[:-1] - 1
    if not overnight:
        r[first] = c[first] / o[first] - 1
    return r


def _matrix(x: np.ndarray, sid: np.ndarray) -> np.ndarray:
    starts = np.flatnonzero(np.r_[True, sid[1:] != sid[:-1]])
    lens = np.diff(np.r_[starts, len(x)])
    out = np.zeros((len(starts), int(lens.max()) if len(lens) else 0))
    col = np.arange(len(x)) - np.repeat(starts, lens)
    out[np.repeat(np.arange(len(starts)), lens), col] = x
    return out


def session_permutation(positions: np.ndarray, bar: np.ndarray, sid: np.ndarray, periods: int,
                        n: int = N_PERM, seed: int = 7) -> PermutationResult:
    """The timing test with whole sessions as blocks: the sessions' exposure
    rows are shuffled across sessions and each is started at a random minute
    (wrapping inside the row), against the real bar returns. A row never
    leaks into another session, and a fixed time-of-day rule meets the same
    exposure at every other time of day."""
    P, R = _matrix(positions, sid), _matrix(bar, sid)
    s, w = P.shape
    if s < 4:
        raise ValueError(f"need at least 4 sessions, got {s}")
    observed = sharpe((P * R).ravel(), periods)
    rng = np.random.default_rng(seed)
    cols = np.arange(w)
    nulls = np.empty(n)
    for i in range(n):
        perm = rng.permutation(s)
        off = rng.integers(0, w, size=s)
        Q = P[perm[:, None], (cols[None, :] - off[:, None]) % w]
        nulls[i] = sharpe((Q * R).ravel(), periods)
    p = float((np.sum(nulls >= observed) + 1) / (n + 1))
    return PermutationResult(observed, nulls, p, n, int(w))


# -- tables -------------------------------------------------------------------------------------


def _session_pnl(ret: np.ndarray, px: pd.DataFrame) -> pd.Series:
    return pd.Series(ret, index=px.index).groupby(px["_session"].to_numpy()).sum()


def tod_minutes(bar_minutes: int, minutes: int = TOD_MINUTES) -> int:
    return max(int(minutes), int(bar_minutes))


def time_of_day(ret: np.ndarray, pos: np.ndarray, px: pd.DataFrame, minutes: int = TOD_MINUTES,
                pnl: np.ndarray | None = None, bar_minutes: int = 1) -> list:
    """P&L by time of day in exchange time: total and per-session return as a
    fraction of capital, money P&L (`pnl`, basis in pnl_basis()) when given,
    and the share of bars in the market. Bars shorter than `minutes` fall in
    clock-aligned buckets (15-minute buckets start at :00/:15/:30/:45); bars
    as long or longer are their own buckets, anchored at the session open as
    resample() builds them, so no bucket claims less time than its bars span.
    A bucket's `to` stops at the session close."""
    mod = px["_mod"].to_numpy()
    size = tod_minutes(bar_minutes, minutes)
    if bar_minutes >= minutes:
        op = px["_open"].to_numpy()
        b = op + ((mod - op) // size) * size
    else:
        b = (mod // size) * size
    df = pd.DataFrame({"b": b, "r": ret, "in": pos != 0, "s": px["_session"].to_numpy(),
                       "p": np.nan if pnl is None else pnl, "c": px["_close"].to_numpy()})
    n_sess = df["s"].nunique() or 1
    out = []
    for k, g in df.groupby("b"):
        p = None if pnl is None else float(g["p"].sum())
        to = min(int(k) + size, int(g["c"].max()))
        out.append({"from": _fmt(int(k)), "to": _fmt(to), "bars": int(len(g)),
                    "total_return": float(g["r"].sum()), "per_session": float(g["r"].sum() / n_sess),
                    "pnl": p, "pnl_per_session": None if p is None else p / n_sess,
                    "in_market": float(g["in"].mean()), "positive_sessions": float(
                        (g.groupby("s")["r"].sum() > 0).mean())})
    return out


def _dist(s: pd.Series, key: str) -> dict:
    traded = s[s != 0]
    q = np.percentile(s.to_numpy(), [5, 25, 50, 75, 95])
    return {"sessions": int(len(s)), "traded_sessions": int(len(traded)),
            "mean": float(s.mean()), "std": float(s.std(ddof=1)) if len(s) > 1 else None,
            "p5": q[0], "p25": q[1], "p50": q[2], "p75": q[3], "p95": q[4],
            "share_positive": float((traded > 0).mean()) if len(traded) else None,
            "best": {"date": str(pd.Timestamp(s.idxmax()).date()), key: float(s.max())},
            "worst": {"date": str(pd.Timestamp(s.idxmin()).date()), key: float(s.min())},
            "histogram": _hist(s.to_numpy())}


def per_session(ret: np.ndarray, px: pd.DataFrame, pnl: np.ndarray | None = None) -> dict:
    """Per-session net return (fraction of capital); `pnl` adds the same table
    in money on pnl_basis()'s basis."""
    s = _session_pnl(ret, px)
    if not len(s):
        return {"sessions": 0}
    out = _dist(s, "return")
    if pnl is not None:
        out["pnl"] = _dist(_session_pnl(pnl, px), "pnl")
    return out


def session_lots(inst: Instrument, sessions) -> tuple[np.ndarray | None, dict]:
    """The lot in force on each session by the dated rules (`lot:<code>`).
    None unless every session has one: a sum over two bases is no number."""
    key = f"lot:{inst.code.upper()}"
    rows = [rules.current(inst.market, key, d) for d in sessions]
    have = [r for r in rows if r and r.get("lot")]
    if not have:
        return None, {"why": f"the rules registry names no lot for {inst.code} on {inst.market}"}
    if len(have) < len(rows):
        return None, {"why": f"the rules registry names a lot for {inst.code} on {len(have)} of "
                             f"{len(rows)} test sessions"}
    return np.array([int(r["lot"]) for r in rows], dtype=float), {
        "lots": sorted({int(r["lot"]) for r in have}), "lot_rules": sorted({r["id"] for r in have})}


def pnl_basis(inst: Instrument, sub: pd.DataFrame, sim: Sim, minutes: int) -> tuple[dict, dict]:
    """Money P&L per bar for one lot (lot in force each session) or, when the
    rules name no lot for every test session, one unit; with the labels a
    screen needs to say which. Returns (arrays, basis)."""
    sess = pd.DatetimeIndex(sub["_session"])
    uniq = pd.DatetimeIndex(sorted(set(sess)))
    lots, info = session_lots(inst, uniq)
    size = np.ones(len(sub)) if lots is None else lots[uniq.get_indexer(sess)]
    ccy = inst.currency
    unit = "unit" if lots is None else "lot"
    what = (f"{ccy or 'price units (currency not known)'} per 1 {unit}"
            + (" (the lot in force each session, from the dated rules)" if lots is not None else ""))
    notes = [f"price move x {unit} size; costs at the run's per-side rates on the fill's notional"]
    if inst.kind == "index" and lots is not None:
        notes.append("index points traded as the future: basis and roll not modelled")
    tz = session(inst.market, uniq[-1])["tz"] if len(uniq) else None
    basis = {"minutes": minutes, "clock": f"exchange time ({tz})" if tz else "exchange time",
             "total_return": "fraction of capital: bar returns after costs summed over the test "
                             "sessions (not compounded)",
             "per_session": "total_return / test sessions",
             "pnl": f"money: {what}, summed over the test sessions",
             "pnl_per_session": "pnl / test sessions",
             "currency": ccy, "pnl_unit": unit, **info, "notes": notes}
    return {"pnl": sim.points * size, "gross": sim.gross_points * size}, basis


HIST_BINS, HIST_CLIP = 48, 0.005


def _hist(x: np.ndarray, bins: int = HIST_BINS, clip: float = HIST_CLIP) -> dict:
    """Traded sessions only (a no-trade session is not a result), with the tails beyond `clip`
    on each side folded into the end bins so one outlier does not flatten the rest; counts
    still add up to every traded session and `clipped` says how many were folded."""
    x = np.asarray(x, dtype=float)
    x = x[x != 0]
    if not len(x) or np.allclose(x, x[0]):
        return {"edges": [], "counts": [], "of": "traded sessions"}
    lo, hi = (float(q) for q in np.quantile(x, [clip, 1.0 - clip]))
    if hi <= lo:
        lo, hi = float(x.min()), float(x.max())
    cnt, edges = np.histogram(np.clip(x, lo, hi), bins=bins, range=(lo, hi))
    return {"edges": [float(e) for e in edges], "counts": [int(c) for c in cnt], "of": "traded sessions",
            "clipped": {"below": int((x < lo).sum()), "above": int((x > hi).sum()), "tail": clip}}


def _money(money: dict, trades: int, basis: dict) -> dict:
    """Test-period money totals on the time-of-day basis (one lot or one unit)."""
    net, gross = float(money["pnl"].sum()), float(money["gross"].sum())
    cum = np.cumsum(money["pnl"])
    dd = float((cum - np.maximum.accumulate(np.r_[0.0, cum])[1:]).min()) if len(cum) else 0.0
    return {"net": net, "gross": gross, "costs": gross - net,
            "cost_per_trade": (gross - net) / trades if trades else None,
            "max_drawdown": min(dd, 0.0), "currency": basis["currency"], "unit": basis["pnl_unit"],
            "basis": basis["pnl"].removesuffix(", summed over the test sessions")
            + "; max_drawdown: deepest fall of cumulative bar P&L from its running peak (from 0)"}


def _metrics(ret: np.ndarray, pos: np.ndarray, trades: list, idx, ppy: int) -> dict:
    eq = pd.Series(np.cumprod(1.0 + ret) * 10_000.0, index=idx)
    bt = BacktestResult("", "", {}, eq, pd.Series(pos, index=idx), pd.Series(ret, index=idx),
                        trades, 10_000.0, periods_per_year=ppy)
    return bt.metrics()


# -- runs ---------------------------------------------------------------------------------------


def _root(lab) -> Path:
    return Path(lab.root) / "intraday"


def _lines(lab) -> list[dict]:
    p = _root(lab) / "runs.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("id"):
            out.append(r)
    return out


def _count(lab, sym: str, extra=()):
    """The Lab's count for the instrument (ledger, floored at the daily runs
    file) floored again at the distinct intraday configurations kept here."""
    mine = {(r["code_sha256"], r.get("split"), r.get("bars"), FAMILY) for r in _lines(lab)
            if r.get("instrument") == sym and r.get("kind") == KIND and r.get("code_sha256")}
    for r in _lines(lab):
        if r.get("kind") == "intraday-robustness" and r.get("instrument") == sym:
            mine |= {tuple(x) for x in r.get("trial_keys", [])}
    return lab._count(sym, lab._runs(), mine | set(extra))


def _store(lab, record: dict, frame: pd.DataFrame | None = None) -> None:
    root = _root(lab)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if frame is not None:
        (root / "returns").mkdir(exist_ok=True)
        frame.to_parquet(root / "returns" / f"{record['id']}.parquet")
    line = json.dumps(clean(record), allow_nan=False, separators=(",", ":"))
    with exclusive(root / "runs.lock"):
        with (root / "runs.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def _rid(lab) -> tuple[str, pd.Timestamp]:
    ts = lab._now()
    return f"{ts:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}", ts


def prepare(lab, symbol: str, bars: str = DEFAULT_BARS):
    inst = lab.instrument(symbol)
    if bars not in BARS:
        raise ValueError(f"bars {bars!r}: one of {', '.join(BARS)}")
    raw, info = load_minutes(lab, inst)
    if not len(raw):
        d = info["dropped"]
        raise NoMinuteBars(f"{inst.id}: no stored minute bar falls inside a session; "
                           f"{sum(d.values()):,} dropped ({d['outside_session']:,} outside session "
                           f"hours, {d['closed_day']:,} on shut days, {d['no_session_rule']:,} with "
                           "no session rule)")
    px = resample(raw, BARS[bars])
    info = {**info, "bars_used": int(len(px)), "bar_minutes": BARS[bars]}
    return inst, px, info


def _split(px: pd.DataFrame, split: str | None) -> tuple[pd.Timestamp, str | None]:
    sess = pd.DatetimeIndex(sorted(set(px["_session"])))
    cut = pd.Timestamp(split or DEFAULT_SPLIT)
    k = int(len(sess) * OFFER_AT)
    offer = str(sess[k].date()) if len(sess) and k >= MIN_BUILD_SESSIONS and \
        len(sess) - k >= MIN_TEST_SESSIONS else None
    return cut, offer


def _cost_model(inst: Instrument, sp: Spec, costs: str, settings: dict | None):
    s = dict(settings or {})
    if inst.market in costing.INDIA and inst.kind not in ("index", "future") and "equity" not in s:
        s["equity"] = "delivery" if sp.overnight else "intraday"
    return costing.model_for(inst, costs, s), s


def _note(info: dict) -> str:
    src = "; ".join(f"{s['source']}, {s['days']} days" for s in info["sources"])
    d = info["dropped"]
    dropped = sum(d.values())
    return (f"{src}: {info['first'][:10]} to {info['last'][:10]}, {info['sessions']:,} sessions, "
            f"{info['bars_used']:,} {info['bar_minutes']}-minute bars"
            + (f"; {dropped:,} bars outside sessions dropped" if dropped else ""))


def run(lab, name: str, symbol: str, split: str | None = None, costs: str = costing.DEFAULT_PRESET,
        cost_settings: dict | None = None, bars: str | None = None) -> dict:
    """One intraday run: built before `split` (default DEFAULT_SPLIT), scored
    after it, recorded as a trial, kept under lab/intraday."""
    return _run(lab, name, symbol, split, costs, cost_settings, bars)[0]


def _run(lab, name, symbol, split, costs, cost_settings, bars) -> tuple[dict, list]:
    code = lab._code(name)
    sp = spec(code)
    bars = bars or sp.bars or DEFAULT_BARS
    inst, px, info = prepare(lab, symbol, bars)
    cut, offer = _split(px, split)
    split_s = str(cut.date())
    sess = pd.DatetimeIndex(px["_session"])
    build_n = len(set(sess[sess < cut]))
    test_n = len(set(sess[sess >= cut]))
    if test_n < MIN_TEST_SESSIONS:
        raise ShortBuild(f"{inst.label()}: only {test_n} sessions of minute bars from {split_s}; "
                         f"the test needs {MIN_TEST_SESSIONS}"
                         + (f". Split at {offer} (60% of the sessions); a new split is a new trial"
                            if offer else ""), offer)
    if build_n < MIN_BUILD_SESSIONS:
        raise ShortBuild(f"{inst.label()}: only {build_n} sessions of minute bars before {split_s}; "
                         f"the build needs {MIN_BUILD_SESSIONS}"
                         + (f". Split at {offer} (60% of the sessions); a new split is a new trial"
                            if offer else ""), offer)
    res = run_script(code, px[["open", "high", "low", "close", "volume"]])
    if res.signal is None:
        raise ValueError(f"{name} never calls long_when, short_when or exit_when")
    model, cs = _cost_model(inst, sp, costs, cost_settings)
    minutes = BARS[bars]
    ppy = periods_per_year(inst, minutes, px.index[-1])
    expiry = _expiry_days(inst, sorted(set(sess))) if sp.expiry != "any" else None
    ok = _entry_ok(px, sp, expiry)
    buy, sell = _costs(px, model)
    test_m = np.asarray(sess >= cut)
    sig = res.signal.to_numpy()
    out = {}
    for part, mask in (("build", ~test_m), ("test", test_m)):
        sub = px[mask]
        s = simulate(sub, sig[mask], sp, buy[mask], sell[mask], ok[mask])
        hold = session_hold(sub, buy[mask], sell[mask], sp.overnight)
        out[part] = (sub, s, hold)
    sub, s, hold = out["test"]
    m = _metrics(s.returns, s.positions, s.trades, sub.index, ppy)
    hm = _metrics(hold.returns, hold.positions, hold.trades, sub.index, ppy)
    bsub, bs, _ = out["build"]
    bm = _metrics(bs.returns, bs.positions, bs.trades, bsub.index, ppy)

    sym, sha = inst.id, _sha(code)
    config = {"kind": KIND, "family": FAMILY, "bars": bars, "model": name, "code": sha,
              "split": split_s, "symbol": legacy_name(sym), **_cost_key(model, cs or None)}
    lab.ledger.record(sym, config, m["sharpe"])
    t, tinfo = _count(lab, sym, {(sha, split_s, bars, FAMILY)})
    bar = market_returns(sub, sp.overnight)
    sid = pd.DatetimeIndex(sub["_session"]).asi8
    perm = session_permutation(s.positions, bar, sid, ppy)
    defl = deflated_sharpe(pd.Series(s.returns), n_trials=t.n_trials, trial_sharpe_std=t.sharpe_std,
                           periods=ppy)
    v = Validation(permutation=perm, deflation=defl, trials=t)
    rid, ts = _rid(lab)
    eq = pd.Series(np.cumprod(1 + s.returns), index=sub.index).groupby(sub["_session"].to_numpy()).last()
    heq = pd.Series(np.cumprod(1 + hold.returns), index=sub.index).groupby(
        sub["_session"].to_numpy()).last()
    sess_dates = pd.DatetimeIndex(sorted(set(sub["_session"])))
    closes = sub.groupby("_session")["close"].last().reindex(sess_dates).to_numpy()
    money, tod_basis = pnl_basis(inst, sub, s, tod_minutes(minutes))
    record = {
        "id": rid, "ts": ts.isoformat(timespec="seconds"), "kind": KIND, "family": FAMILY,
        "model": name, "symbol": label(sym), "instrument": sym, "market": inst.market,
        "currency": inst.currency, "bars": bars, "bar_minutes": minutes, "periods_per_year": ppy,
        "periods_note": f"{inst.periods_per_year} sessions a year x "
                        f"{bars_per_session(inst.market, px.index[-1], minutes)} bars a session",
        "code_sha256": sha, "hypothesis": sb.hypothesis(code), "params": sb.param_count(code),
        "lint": sb.lint(code), "split": split_s, "spec": sp.as_dict(),
        "data": {**info, "note": _note(info), "build_sessions": build_n, "test_sessions": test_n},
        "fills": "signal at a bar's close fills at the next bar's open; stop before target inside "
                 "a bar; a bar opening through a level fills at its open; costs per side on the "
                 "fill's session date",
        "test_sharpe": m["sharpe"], "build_sharpe": bm["sharpe"], "hold_sharpe": hm["sharpe"],
        "hold": hm, "test": m, "build": bm,
        "benchmark": "long from each session's first bar open to its last bar close"
                     + (" and held overnight" if sp.overnight else ""),
        "sharpe_ci": list(sb.sharpe_ci(pd.Series(s.returns), ppy)),
        "exits": s.reasons, "trades_n": len(s.trades),
        "trade_returns": [float(t.return_pct) for t in s.trades], "test_sessions": test_n,
        "last_close": float(px["close"].iloc[-1]),
        "costs": model.table(sess_dates, closes),
        "gross_test_return": float(np.prod(1 + s.gross) - 1),
        "time_of_day": time_of_day(s.returns, s.positions, sub, pnl=money["pnl"],
                                   bar_minutes=minutes),
        "time_of_day_basis": tod_basis,
        "test_pnl": _money(money, len(s.trades), tod_basis),
        "per_session": per_session(s.returns, sub, money["pnl"]),
        "trials": tinfo,
        "dsr": defl.deflated, "expected_max_sharpe": defl.expected_max_sharpe,
        "p_timing": perm.p_value, "timing_significant": perm.significant,
        "timing_sharpe": perm.observed_sharpe, "n_permutations": perm.n_permutations,
        "timing_method": "whole sessions shuffled, each started at a random minute",
        "passes": v.passes, "verdict": v.verdict(),
        "equity": [[str(pd.Timestamp(d).date()), round(float(x), 6)] for d, x in eq.items()],
        "hold_equity": [[str(pd.Timestamp(d).date()), round(float(x), 6)] for d, x in heq.items()],
        "split_offer": offer if build_n < MIN_SEARCH_SESSIONS else None,
        "resolved": inst.note,
    }
    if sp.expiry != "any":
        record["data"]["expiry_days"] = int(expiry.sum()) if expiry is not None else None
    frame = pd.DataFrame({"ret": s.returns, "pos": s.positions, "bar": bar,
                          "session": sub["_session"].to_numpy()}, index=sub.index.tz_convert("UTC"))
    _store(lab, record, frame)
    return clean(record), s.trades


def runs(lab, symbol: str | None = None) -> list[dict]:
    """Kept intraday runs, newest first, re-judged at today's trial count."""
    rows = [r for r in _lines(lab) if r.get("kind") == KIND]
    if symbol:
        sym = lab.instrument(symbol).id
        rows = [r for r in rows if r.get("instrument") == sym]
    out = []
    counts: dict = {}
    for r in reversed(rows):
        sym = r["instrument"]
        if sym not in counts:
            counts[sym] = _count(lab, sym)
        t, tinfo = counts[sym]
        now = {"dsr": None, "passes": False, "trials": tinfo}
        f = _frame(lab, r["id"])
        if f is not None and len(f) >= 20 and r.get("p_timing") is not None:
            d = deflated_sharpe(f["ret"], n_trials=t.n_trials, trial_sharpe_std=t.sharpe_std,
                                periods=r["periods_per_year"])
            now.update(dsr=d.deflated, passes=bool(d.deflated > DSR_BAR and r["p_timing"] < 0.05))
        keep = {k: r.get(k) for k in ("id", "ts", "model", "symbol", "instrument", "bars", "split",
                                      "test_sharpe", "build_sharpe", "hold_sharpe", "p_timing",
                                      "trades_n", "verdict")}
        out.append(clean({**keep, "dsr_at_run": r.get("dsr"), "passes_at_run": r.get("passes"),
                          "trials_at_run": r.get("trials"), **now}))
    return out


def judge(lab, r: dict) -> dict:
    """A kept intraday run deflated at today's trial count, with the Lab's
    gate and wording, so promotion reads the same verdict the board would."""
    t, tinfo = _count(lab, r["instrument"])
    now = {"dsr": None, "expected_max_sharpe": None, "passes": False, "trials": tinfo,
           "verdict": "no saved returns to deflate"}
    f, p = _frame(lab, r["id"]), r.get("p_timing")
    if f is None or len(f) < 20 or p is None:
        return now
    v = Validation(
        permutation=PermutationResult(r.get("timing_sharpe") or 0.0, np.empty(0), float(p),
                                      r.get("n_permutations", N_PERM), 20),
        deflation=deflated_sharpe(f["ret"], n_trials=t.n_trials, trial_sharpe_std=t.sharpe_std,
                                  periods=r["periods_per_year"]),
        trials=t)
    now.update(dsr=v.deflation.deflated, expected_max_sharpe=v.deflation.expected_max_sharpe,
               passes=v.passes, verdict=v.verdict())
    return now


def get(lab, rid: str) -> dict:
    for r in _lines(lab):
        if r.get("id") == rid:
            return r
    raise ValueError(f"no intraday run with id {rid!r}")


def _frame(lab, rid: str) -> pd.DataFrame | None:
    p = _root(lab) / "returns" / f"{rid}.parquet"
    try:
        return pd.read_parquet(p) if p.exists() else None
    except Exception:
        return None


# -- forward runs -------------------------------------------------------------------------------


def _app_lab():
    from shunkan import config
    from shunkan.backtest.trials import TrialLedger
    from shunkan.data.provider import get_provider
    from shunkan.lab.lab import Lab
    from shunkan.store import HistoryArchive

    return Lab(config.APP_DIR / "lab", get_provider(), TrialLedger(config.APP_DIR / "trials.json"),
               HistoryArchive())


def forward_bars(inst_id: str, since, lab=None, warmup_sessions: int = 0) -> pd.DataFrame:
    """Minute bars stamped strictly after `since`, inside their sessions, from
    the same loader and sources as the intraday Lab, on a UTC index with each
    bar's source in `source`. `warmup_sessions` adds that many sessions at or
    before `since` so a model's indicators start where the run's did; the
    forward runner never trades them."""
    lab = lab or _app_lab()
    df, info = load_minutes(lab, lab.instrument(inst_id))
    t = pd.Timestamp(since)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    utc = df.index.tz_convert("UTC")
    keep = np.asarray(utc > t)
    if warmup_sessions > 0:
        early = sorted(set(df["_session"][~keep]))[-int(warmup_sessions):]
        keep |= np.asarray(df["_session"].isin(early))
    names = [s["source"] for s in info["sources"]]
    out = df.loc[keep, ["open", "high", "low", "close", "volume"]].copy()
    out["source"] = [names[i] for i in df.loc[keep, "_src"].to_numpy()]
    out.index = utc[keep]
    return out


def session_bars(raw: pd.DataFrame, inst: Instrument, bars: str = DEFAULT_BARS) -> pd.DataFrame:
    """Minute bars from any source as the intraday Lab trades them: cleaned,
    outside-session bars dropped, resampled inside sessions. A naive index is
    read as UTC. The `_src` column indexes `attrs["sources"]`."""
    r = session_rule(inst.market, date.today())
    if r is None:
        raise NoMinuteBars(f"{inst.id}: no session rule for {inst.market} in the rules registry")
    idx = pd.DatetimeIndex(raw.index)
    idx = idx.tz_localize("UTC") if idx.tz is None else idx
    raw = raw.set_axis(idx.tz_convert(r["tz"]))
    src = raw["source"].astype(str) if "source" in raw else pd.Series("supplied", index=raw.index)
    src = src[~src.index.duplicated(keep="last")]
    df = _clean_bars(raw)
    names = sorted(set(src))
    df["_src"] = src.reindex(df.index).map({n: i for i, n in enumerate(names)}).fillna(0).astype(int)
    df, _ = _sessions(df, inst.market, r["tz"])
    out = resample(df, BARS[bars])
    out.attrs["sources"] = names
    return out


def session_end(market: str, day) -> pd.Timestamp | None:
    """A session's close by the rules row in force, in UTC."""
    s = session(market, day)
    if s["close"] is None:
        return None
    local = pd.Timestamp(pd.Timestamp(day).date()) + pd.Timedelta(minutes=_hm(s["close"]))
    return local.tz_localize(s["tz"]).tz_convert("UTC")


def coverage(lab, symbol: str, bars: str = DEFAULT_BARS) -> dict:
    inst, px, info = prepare(lab, symbol, bars)
    return clean({"symbol": inst.label(), "instrument": inst.id, "bars": bars,
                  "periods_per_year": periods_per_year(inst, BARS[bars], px.index[-1]),
                  **info, "note": _note(info)})


def examples() -> list[dict]:
    return [{"name": k, "code": v, "hypothesis": sb.hypothesis(v), "spec": spec(v).as_dict()}
            for k, v in EXAMPLES.items()]


# -- robustness ---------------------------------------------------------------------------------


def _cell(code, ohlc, px, settings, buy, sell, expiry, memo):
    res = run_script(code, ohlc, settings, memo)
    if res.signal is None:
        raise ValueError("the model never calls long_when, short_when or exit_when")
    sp = spec(code, settings)
    ok = _entry_ok(px, sp, expiry)
    return simulate(px, res.signal.to_numpy(), sp, buy, sell, ok)


def robustness(lab, name: str, symbol: str, x: str | None = None, y: str | None = None,
               split: str | None = None, costs: str = costing.DEFAULT_PRESET,
               cost_settings: dict | None = None, bars: str | None = None) -> dict:
    """The intraday model on more than one setting and one stretch of
    sessions: the declared-settings map (every cell a counted trial, chosen
    on build sessions only), the plateau around the build peak and the
    written defaults, PBO on per-session returns, a walk-forward over
    sessions (each design one trial), trade Monte Carlo on the test trades,
    then the gated run itself, which pays for the search."""
    code = lab._code(name)
    sp0 = spec(code)
    bars = bars or sp0.bars or DEFAULT_BARS
    declared = declared_settings(code)
    x, y, held, map_note = lab._axes(declared, x, y)
    inst, px, info = prepare(lab, symbol, bars)
    cut, offer = _split(px, split)
    split_s = str(cut.date())
    sess = pd.DatetimeIndex(px["_session"])
    uniq = pd.DatetimeIndex(sorted(set(sess)))
    nb = int((uniq < cut).sum())
    if nb < MIN_SEARCH_SESSIONS:
        raise ShortBuild(f"{inst.label()}: only {nb} sessions before {split_s}; the search needs "
                         f"{MIN_SEARCH_SESSIONS}" + (f". Split at {offer} (60% of the sessions); a "
                                                    "new split is a new trial" if offer else ""), offer)
    minutes = BARS[bars]
    ppy = periods_per_year(inst, minutes, px.index[-1])
    spd = inst.periods_per_year
    model, cs = _cost_model(inst, sp0, costs, cost_settings)
    buy, sell = _costs(px, model)
    expiry = _expiry_days(inst, uniq) if sp0.expiry != "any" else None
    sym, sha = inst.id, _sha(code)
    base = {"family": FAMILY, "bars": bars, "model": name, "code": sha, "symbol": legacy_name(sym),
            **_cost_key(model, cs or None)}
    trial_keys: list = []
    grid = plateaus = pbo = wf = None
    if x:
        dx = next(d for d in declared if d["name"] == x)
        dy = next(d for d in declared if d["name"] == y)
        xs, ys = dx["values"], dy["values"]
        if len(xs) * len(ys) > rb.MAX_CELLS:
            raise ValueError(f"the map has {len(xs) * len(ys)} cells; at most {rb.MAX_CELLS}")
        combos = [{**held, x: a, y: b} for a in xs for b in ys]
        per = {}
        bsh = np.zeros((len(xs), len(ys)))
        tsh = np.zeros_like(bsh)
        test_m = np.asarray(sess >= cut)
        ohlc = px[["open", "high", "low", "close", "volume"]]
        memo = Memo(ohlc)
        for n_, c in enumerate(combos):
            s = _cell(code, ohlc, px, c, buy, sell, expiry, memo)
            i, j = divmod(n_, len(ys))
            bsh[i, j] = sharpe(s.returns[~test_m], ppy)
            tsh[i, j] = sharpe(s.returns[test_m], ppy)
            per[f"{x}={c[x]},{y}={c[y]}"] = _session_pnl(s.returns, px).reindex(uniq, fill_value=0.0)
        items = [({**base, "kind": "lab-intraday-grid", "split": split_s, "settings": c}, tsh.ravel()[k])
                 for k, c in enumerate(combos)]
        lab.ledger.record_many(sym, items)
        trial_keys += [(sha, split_s, bars, json.dumps(c, sort_keys=True)) for c in combos]
        pi, pj = np.unravel_index(int(np.argmax(bsh)), bsh.shape)
        di, dj = xs.index(dx["default"]), ys.index(dy["default"])
        plateaus = {"peak": {**rb.plateau(bsh, pi, pj), "settings": combos[pi * len(ys) + pj]},
                    "default": {**rb.plateau(bsh, di, dj), "settings": combos[di * len(ys) + dj]}}
        build_cols = {k: v[v.index < cut] for k, v in per.items()}
        pbo = rb.pbo_cscv(build_cols)
        if pbo and pbo.get("logits"):
            pbo["logits"] = [round(v, 4) for v in pbo["logits"]]
        grid = {"x": x, "y": y, "xs": xs, "ys": ys, "held": held, "cells": len(combos),
                "build_sharpe": bsh.tolist(), "test_sharpe": tsh.tolist(),
                "peak": {"i": int(pi), "j": int(pj), "settings": combos[pi * len(ys) + pj]},
                "default": {"i": di, "j": dj, "settings": combos[di * len(ys) + dj]}}
        mat = pd.DataFrame(per)
        wf = {}
        wf_items = []
        for is_n in WF_IS:
            for oos_n in WF_OOS:
                w = _walk(mat, is_n, oos_n, spd)
                wf[f"{is_n}/{oos_n}"] = w
                if w["windows"]:
                    wf_items.append(({**base, "kind": "lab-intraday-wf", "is_sessions": is_n,
                                      "oos_sessions": oos_n, "x": x, "y": y,
                                      "ranges": {x: xs, y: ys}, "held": held}, w["oos_sharpe"]))
                    trial_keys.append((sha, "wf", bars, f"{is_n}/{oos_n}"))
        if wf_items:
            lab.ledger.record_many(sym, wf_items)
    run_out, test_trades = _run(lab, name, symbol, split_s, costs, cost_settings, bars)
    mc = rb.trade_monte_carlo(test_trades)
    steps = _funnel(sb.hypothesis(code), inst.label(), run_out, plateaus, pbo, wf, map_note)
    out, survived, verdict = lab._read_funnel(steps)
    rid, ts = _rid(lab)
    result = clean({
        "id": rid, "ts": ts.isoformat(timespec="seconds"), "kind": "intraday-robustness",
        "family": FAMILY, "model": name, "symbol": label(sym), "instrument": sym, "bars": bars,
        "split": split_s, "code_sha256": sha, "hypothesis": sb.hypothesis(code),
        "periods_per_year": ppy, "data": run_out["data"], "x": x, "y": y, "held": held,
        "map_note": map_note, "grid": grid, "plateau": plateaus, "pbo": pbo, "walk_forward": wf,
        "trade_mc": mc, "run": {k: run_out.get(k) for k in ("id", "test_sharpe", "build_sharpe",
                                                             "hold_sharpe", "dsr", "p_timing",
                                                             "passes", "verdict", "trials")},
        "funnel": out, "survived": survived, "verdict": verdict,
        "not_measured": ["random entries, jitter and the cross-check are not built for "
                         "intraday runs yet; they are left out of the funnel, not passed"],
        "trial_keys": [list(k) for k in trial_keys],
    })
    _store(lab, result)
    return result


def _walk(mat: pd.DataFrame, is_n: int, oos_n: int, spd: int) -> dict:
    """Rolling walk-forward on per-session returns: pick the best in-sample
    cell on `is_n` sessions, hold it for the next `oos_n`, roll by `oos_n`."""
    vals = mat.to_numpy()
    n = len(vals)
    picks, oos, ins = [], [], []
    for a in range(0, n - is_n - oos_n + 1, oos_n):
        isr = vals[a:a + is_n]
        sd = isr.std(axis=0, ddof=1)
        sr = np.where(sd > 1e-12, isr.mean(axis=0) / np.where(sd > 1e-12, sd, 1), -np.inf)
        k = int(np.argmax(sr))
        picks.append({"from": str(mat.index[a + is_n].date()), "cell": str(mat.columns[k])})
        oos.append(vals[a + is_n:a + is_n + oos_n, k])
        ins.append(isr[:, k].mean())
    if not oos:
        return {"windows": 0, "oos_sharpe": None, "wfe": None, "picks": []}
    o = np.concatenate(oos)
    oos_mean, is_mean = float(o.mean()), float(np.mean(ins))
    return {"windows": len(picks), "oos_sharpe": sharpe(o, spd),
            "wfe": oos_mean / is_mean if is_mean > 0 else None,
            "oos_mean": oos_mean, "is_mean": is_mean, "picks": picks[-20:]}


def _funnel(hyp, sym, run_out, plateaus, pbo, wf, why) -> list:
    def na(reason):
        return f"not measured: {reason}; an unmeasured check does not pass"

    def num(v, f="{:.2f}"):
        return "n/a" if v is None else f.format(v)

    steps = [("written hypothesis", hyp is not None, hyp or "no hypothesis line")]
    ts, hs = run_out.get("test_sharpe"), run_out.get("hold_sharpe")
    steps.append(("test Sharpe beats holding the session", None if ts is None or hs is None else ts > hs,
                  f"test Sharpe {num(ts)} against {num(hs)} for the session hold"))
    dsr, n = run_out.get("dsr"), (run_out.get("trials") or {}).get("n")
    steps.append((f"deflated Sharpe > {DSR_BAR}", None if dsr is None else dsr > DSR_BAR,
                  f"DSR {num(dsr)} at {n} trials on {sym}, this search included"))
    p = run_out.get("p_timing")
    steps.append(("timing p < 0.05", None if p is None else p < 0.05,
                  f"session-block permutation p = {num(p, '{:.3f}')}"))
    if plateaus is None:
        steps.append(("not an isolated peak", None, na(why)))
    else:
        d = plateaus["default"]
        steps.append(("not an isolated peak", not d["isolated"], f"as written: {d['verdict']}; "
                      f"build peak: {plateaus['peak']['verdict']}"))
    pb = f"PBO < {rb.PBO_PASS:g}"
    if pbo is None:
        steps.append((pb, None, na(why)))
    elif pbo.get("pbo") is None:
        steps.append((pb, None, na(pbo.get("reason", "too few sessions"))))
    else:
        steps.append((pb, pbo["pbo"] < rb.PBO_PASS, pbo["verdict"]))
    w = (wf or {}).get(f"{WF_IS[0]}/{WF_OOS[0]}")
    name = "walk-forward efficiency >= 0.5"
    if wf is None:
        steps.append((name, None, na(why)))
    elif not w or w["wfe"] is None:
        steps.append((name, None, na("too few sessions, or the in-sample picks did not make money")))
    else:
        steps.append((name, w["wfe"] >= 0.5, f"{WF_IS[0]} sessions in / {WF_OOS[0]} out: out of "
                      f"sample keeps {w['wfe']:.0%} of the in-sample return over {w['windows']} windows"))
    return steps

