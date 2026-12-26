"""Dated market rules: what was in force on a day, per market.

Costs, expiry days, lot sizes and settlement cycles change on dates, and a
backtest charged at today's rules is wrong about every day before the last
change. The rows live in india.json and us.json, one per published change,
each with its source and whether it was read in a primary document. Nothing
is dropped: an unverified, secondary, duplicate or conflicting row stays and
says so in `flags`.

A row belongs to zero or more series (`keys`); the row of a series in force on
a day is the latest one dated on or before it, unless its `until` has passed
(a waiver that lapsed leaves the series empty, and the general rule applies).
Rows that were announced and never implemented are never in force.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from functools import lru_cache
from importlib import resources

import pandas as pd

REGISTRY = {"NSE": "india", "BSE": "india", "NFO": "india", "BFO": "india", "US": "us",
            "INDIA": "india", "IN": "india"}


def registry(market: str | None) -> str | None:
    """The registry a market's rules are in, or None when there is none."""
    if not market:
        return None
    m = str(market).strip()
    return m.lower() if m.lower() in ("india", "us") else REGISTRY.get(m.upper())


@lru_cache(maxsize=None)
def _doc(name: str) -> dict:
    return json.loads(resources.files(__name__).joinpath(f"{name}.json").read_text(encoding="utf-8"))


def load(market: str) -> dict:
    name = registry(market)
    if name is None:
        raise ValueError(f"no rules registry for market {market!r}")
    return _doc(name)


def rows(market: str) -> list[dict]:
    return load(market)["rows"]


def _day(d) -> date:
    return pd.Timestamp(d).date()


def _live(r: dict, day: date) -> bool:
    if "not implemented" in r["flags"]:
        return False
    if _day(r["effective_from"]) > day:
        return False
    return r.get("until") is None or day <= _day(r["until"])


def _matches(r: dict, family, instrument) -> bool:
    if family is not None:
        f = family.lower()
        if r["family"].lower() != f and not any(k == f or k.startswith(f + ":") for k in r["keys"]):
            return False
    if instrument is not None:
        s = str(instrument).upper()
        if s not in r.get("symbols", ["*"]) and "*" not in r.get("symbols", ["*"]) \
                and s not in r["instrument"].upper():
            return False
    return True


@lru_cache(maxsize=None)
def _series(name: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in _doc(name)["rows"]:
        for k in r["keys"]:
            out.setdefault(k, []).append(r)
    for v in out.values():
        v.sort(key=lambda r: r["effective_from"])
    return out


def current(market: str, key: str, day) -> dict | None:
    """The row of one series in force on `day`, or None."""
    name, d = registry(market), _day(day)
    if name is None:
        return None
    hits = [r for r in _series(name).get(key, ()) if _day(r["effective_from"]) <= d
            and "not implemented" not in r["flags"]]
    if not hits:
        return None
    r = hits[-1]
    return r if r.get("until") is None or d <= _day(r["until"]) else None


def first(market: str, key: str) -> dict | None:
    """The earliest row of a series: the rule charged, and labelled unsourced,
    for days before the registry reaches."""
    name = registry(market)
    s = _series(name).get(key, []) if name else []
    live = [r for r in s if "not implemented" not in r["flags"]]
    return live[0] if live else None


def on(market: str, day, family: str | None = None, instrument: str | None = None) -> list[dict]:
    """Every row in force on `day`: per series the latest live row, plus rows
    that belong to no series and have taken effect (and not lapsed).
    `family` matches the row's family or a series prefix (`stt`, `txn`,
    `sec31`); `instrument` a symbol the row names, `*` rows, or its text."""
    name, d = registry(market), _day(day)
    if name is None:
        return []
    picked = {id(r): r for k in _series(name) if (r := current(name, k, d)) is not None}
    loose = [r for r in _doc(name)["rows"] if not r["keys"] and _live(r, d)]
    out = [r for r in (*picked.values(), *loose) if _matches(r, family, instrument)]
    return sorted(out, key=lambda r: (r["effective_from"], r["id"]))


def events(market: str, start=None, end=None) -> list[dict]:
    """Dated changes that split a backtest into regimes, one per day, from the
    rows marked `regime`, between `start` and `end` inclusive."""
    name = registry(market)
    if name is None:
        return []
    lo = _day(start) if start is not None else date.min
    hi = _day(end) if end is not None else date.max
    by: dict[str, dict] = {}
    for r in _doc(name)["rows"]:
        if r.get("regime") and lo <= _day(r["effective_from"]) <= hi:
            e = by.setdefault(r["effective_from"], {"date": r["effective_from"], "titles": [], "ids": []})
            e["titles"].append(r["regime"])
            e["ids"].append(r["id"])
    return [by[k] for k in sorted(by)]


# -- trading calendars -------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _nse() -> dict:
    return json.loads(resources.files(__name__).joinpath("nse_calendar.json").read_text(encoding="utf-8"))


def _observed(d: date, saturday_back: bool = True) -> date | None:
    if d.weekday() == 5:
        return d - timedelta(days=1) if saturday_back else None
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last(year: int, month: int, weekday: int) -> date:
    d = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(y: int) -> date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(y, month, day + 1)


# Unscheduled NYSE closures since 1985 (ICE/NYSE notices; 2025-01-09 is US-040).
NYSE_SPECIAL = {"1985-09-27": "Hurricane Gloria", "1994-04-27": "President Nixon funeral",
                "2001-09-11": "September 11", "2001-09-12": "September 11", "2001-09-13": "September 11",
                "2001-09-14": "September 11", "2004-06-11": "President Reagan funeral",
                "2007-01-02": "President Ford mourning", "2012-10-29": "Hurricane Sandy",
                "2012-10-30": "Hurricane Sandy", "2018-12-05": "President G.H.W. Bush mourning",
                "2025-01-09": "President Carter mourning"}
NYSE_SOURCES = ["NYSE Rule 7.2 holidays and NYSE hours-calendars page (US-038)",
                "ICE 27-Dec-2021 calendar release: Juneteenth from 2022 (US-039)",
                "ICE 30-Dec-2024: closed 9-Jan-2025 (US-040)",
                "unscheduled closures before 2025 from NYSE/ICE notices, not re-read in this task"]


@lru_cache(maxsize=None)
def nyse_holidays(year: int) -> dict[date, str]:
    """Full-day NYSE closures in a year by the exchange's rules: a Saturday
    holiday is taken the Friday before, a Sunday one the Monday after, except
    New Year's Day on a Saturday, which is not made up. MLK Day from 1998,
    Juneteenth from 2022."""
    out: dict[date, str] = {}

    def add(d, name, back=True):
        o = _observed(d, back)
        if o is not None and o.year == year:
            out[o] = name

    add(date(year, 1, 1), "New Year's Day", back=False)
    add(date(year + 1, 1, 1), "New Year's Day", back=False)
    if year >= 1998:
        out[_nth(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    out[_nth(year, 2, 0, 3)] = "Washington's Birthday"
    out[_easter(year) - timedelta(days=2)] = "Good Friday"
    out[_last(year, 5, 0)] = "Memorial Day"
    if year >= 2022:
        add(date(year, 6, 19), "Juneteenth")
    add(date(year, 7, 4), "Independence Day")
    out[_nth(year, 9, 0, 1)] = "Labor Day"
    out[_nth(year, 11, 3, 4)] = "Thanksgiving Day"
    add(date(year, 12, 25), "Christmas Day")
    for k, v in NYSE_SPECIAL.items():
        d = date.fromisoformat(k)
        if d.year == year:
            out[d] = v
    return out


def calendar(market: str) -> dict:
    """What the market's trading calendar covers and where it comes from:
    {covered: (first, last) or None, sources, method}."""
    name = registry(market)
    if name == "india":
        c = _nse()
        return {"covered": tuple(c["covered"]), "sources": c["sources"], "method": c["method"]}
    if name == "us":
        return {"covered": ("1990-01-01", f"{date.today().year + 2}-12-31"), "sources": NYSE_SOURCES,
                "method": "NYSE holiday rules plus listed unscheduled closures"}
    return {"covered": None, "sources": [], "method": "no trading calendar for this market"}


def closed(market: str, day) -> str | None:
    """Why the market was shut on `day` (weekend or the holiday's name), None
    when it was open or the calendar does not cover the day."""
    d, name = _day(day), registry(market)
    if name == "india":
        c = _nse()
        iso = d.isoformat()
        if not c["covered"][0] <= iso <= c["covered"][1]:
            return None
        if d.weekday() >= 5:
            return None if iso in c["open_weekends"] else "weekend"
        return c["closed"].get(iso)
    if name == "us":
        if d.weekday() >= 5:
            return "weekend"
        return nyse_holidays(d.year).get(d)
    return None


def covers(market: str, day) -> bool:
    c = calendar(market)["covered"]
    return c is not None and c[0] <= _day(day).isoformat() <= c[1]


def sessions(market: str, start, end) -> pd.DatetimeIndex:
    """Trading days between start and end inclusive, within the calendar's coverage."""
    c = calendar(market)["covered"]
    if c is None:
        return pd.DatetimeIndex([])
    lo, hi = max(pd.Timestamp(start), pd.Timestamp(c[0])), min(pd.Timestamp(end), pd.Timestamp(c[1]))
    if lo > hi:
        return pd.DatetimeIndex([])
    days = pd.date_range(lo, hi, freq="D")
    return pd.DatetimeIndex([d for d in days if closed(market, d) is None])


def add_sessions(market: str, day, n: int) -> date:
    """The trading day n sessions after `day` (settlement dates)."""
    d = _day(day)
    while n > 0:
        d += timedelta(days=1)
        if closed(market, d) is None:
            n -= 1
    return d


# -- expiry days -------------------------------------------------------------------------------

def expiry_weekday(market: str, symbol: str, cadence: str, day) -> tuple[int | None, dict | None]:
    """The weekday (0 = Monday) contracts of `symbol` expiring around `day`
    expire on, by cadence 'weekly' or 'monthly', and the row that says so.
    (None, row) when the series has no weekly contracts then; (None, None)
    when the registry has no rule for it."""
    r = current(market, f"expiry:{cadence}:{str(symbol).upper()}", day)
    return (r.get("weekday") if r else None), r


def expected_expiry(market: str, symbol: str, cadence: str, day) -> tuple[date | None, dict | None]:
    """The expiry the rules give for the month (monthly) or week (weekly) of
    `day`: the rule's weekday, moved to the previous trading day while the
    market is shut (the holiday_rule rows)."""
    d = _day(day)
    wd, row = expiry_weekday(market, symbol, cadence, d)
    if wd is None:
        return None, row
    if cadence == "monthly":
        e = _last(d.year, d.month, wd)
    else:
        e = d - timedelta(days=d.weekday()) + timedelta(days=wd)
    while closed(market, e) is not None:
        e -= timedelta(days=1)
    return e, row


def check_expiries(market: str, contracts, through) -> dict:
    """Compare the expiries an exchange's own files show with the rules.

    `contracts` are (kind, symbol, expiry, first_day, last_day) as traded in
    the files up to `through`. A contract that stopped trading while the
    market was open before its expiry was re-dated (NSE moves listed
    contracts when an expiry rule changes) and is not an expiry. Every real
    expiry must be the month's monthly expiry by the rules or a weekly one
    (a weekly moved back across a weekend by a holiday is read against the
    next week's rule too), and every month the files show must hold the
    monthly expiry the rules give. The files win: every disagreement is
    returned, none corrected."""
    end = _day(through)
    real: dict[str, set[date]] = {}
    redated = []
    for kind, sym, exp, first_day, last_day in contracts:
        e, last_d = _day(exp), _day(last_day)
        if last_d < e and last_d < end and any(
                closed(market, last_d + timedelta(days=k)) is None
                for k in range(1, (min(e, end) - last_d).days + 1)):
            redated.append({"kind": kind, "symbol": sym, "expiry": str(e), "last_traded": str(last_d)})
        else:
            real.setdefault(sym, set()).add(e)
    out = {"checked": 0, "agree": 0, "disagree": [], "missing_monthly": [], "no_rule": {},
           "redated": redated}
    for sym, days in sorted(real.items()):
        if current(market, f"expiry:monthly:{sym}", max(days)) is None and \
                first(market, f"expiry:monthly:{sym}") is None:
            out["no_rule"][sym] = len(days)
            continue
        for e in sorted(days):
            m, mrow = expected_expiry(market, sym, "monthly", e)
            w, wrow = expected_expiry(market, sym, "weekly", e)
            if w != e:
                w2, wrow2 = expected_expiry(market, sym, "weekly", e + timedelta(days=7 - e.weekday()))
                if w2 == e:
                    w, wrow = w2, wrow2
            out["checked"] += 1
            if e in (m, w):
                out["agree"] += 1
                continue
            out["disagree"].append({
                "symbol": sym, "expiry": str(e), "weekday": e.strftime("%A"),
                "monthly_rule": str(m) if m else None, "weekly_rule": str(w) if w else None,
                "rows": [r["id"] for r in (mrow, wrow) if r], "beyond_calendar": not covers(market, e)})
        for y, mo in sorted({(e.year, e.month) for e in days}):
            month_end = date(y + mo // 12, mo % 12 + 1, 1) - timedelta(days=1)
            m, row = expected_expiry(market, sym, "monthly", month_end)
            if row is not None:
                eff = _day(row["effective_from"])
                before, _ = expected_expiry(market, sym, "monthly", eff - timedelta(days=1))
                if m is not None and m < eff or before in days and before < eff and \
                        (before.year, before.month) == (y, mo):
                    m = before
            if m is not None and m <= end and m not in days and covers(market, m):
                out["missing_monthly"].append({"symbol": sym, "month": f"{y}-{mo:02d}",
                                               "rules_say": str(m), "row": row["id"]})
    return out


def check_lots(market: str, contracts) -> dict:
    """Lot sizes the files show for futures against the lot rule in force on
    the day each contract first traded. `contracts` are (symbol, expiry,
    first_day, lot). Disagreements are returned, never corrected."""
    out = {"checked": 0, "agree": 0, "disagree": [], "no_rule": {}}
    for sym, exp, first_day, lot in contracts:
        r = current(market, f"lot:{sym}", first_day)
        if r is None:
            out["no_rule"][sym] = out["no_rule"].get(sym, 0) + 1
            continue
        out["checked"] += 1
        if r["lot"] == lot:
            out["agree"] += 1
        else:
            out["disagree"].append({"symbol": sym, "expiry": str(exp), "first_traded": str(first_day),
                                    "lot": lot, "rules_say": r["lot"], "row": r["id"]})
    return out
