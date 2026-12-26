"""`shunkan fetch fo`: NSE F&O bhavcopies to this machine, one polite request at a time.

Every calendar day is asked for once (NSE holds weekend sessions now and then);
a 404 more than FINAL_AFTER days old leaves {YYYYMMDD}.missing (a weekday's only
between two sessions on disk, and never on a run that ends at the gap stop), so a
rerun asks only for what is neither on disk nor known missing; others are asked again. Requests go one at a time, PAUSE seconds
apart, as shunkan/<version>. The first 403, HTML body, reset or wrong file, or
the second timeout, stops the walk: nothing more is asked for.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from pathlib import Path

import httpx

from shunkan import __version__
from shunkan.data import fo_bhav, nse_archive
from shunkan.data.provider import DataError, FetchFailed, Unpublished
from shunkan.markets import today_ist

USER_AGENT = f"shunkan/{__version__}"
HEADERS = {**nse_archive.HEADERS, "User-Agent": USER_AGENT}
PAUSE = 1.0
GAP_LIMIT = 14
FINAL_AFTER = 7
MB_LEGACY, MB_UDIFF = 0.45, 1.25
TERMS = ("NSE terms of use: these files are for your own use on this machine; NSE bars "
         "automated collection and redistribution (https://www.nseindia.com/static/nse-terms-of-use)")
RESUME = ("nothing more was asked for; run the same command later to resume, or download the "
          "zips in a browser and run `shunkan fetch fo --from DIR`")


def make_client() -> httpx.Client:
    return httpx.Client(headers=HEADERS, timeout=20.0)


def recent_days(today: date):
    d = today
    while True:
        yield d
        d -= timedelta(days=1)


def since_days(start: date, today: date):
    d = start
    while d <= today:
        yield d
        d += timedelta(days=1)


def plan(days, need, root=None) -> list[date]:
    """Weekdays the walk would ask for, counting each as a session until `need` is met."""
    got, todo = 0, []
    for d in days:
        if need is not None and got + len(todo) >= need:
            break
        s = fo_bhav.status(d, root)
        if s == "file":
            got += 1
        elif s == "absent" and d.weekday() < 5:
            todo.append(d)
    return todo


def estimate_mb(days) -> float:
    return sum(MB_UDIFF if d >= fo_bhav._UDIFF_FROM else MB_LEGACY for d in days)


def fetch(days, need=None, root=None, client=None, today=None, pause=None, sleep=time.sleep,
          out=print) -> dict:
    today = today or today_ist()
    pause = PAUSE if pause is None else pause
    own = client is None
    client = make_client() if own else client
    res = {"sessions": 0, "fetched": 0, "bytes": 0, "gaps": 0, "requests": 0, "stopped": None}
    last, timeouts, gap, held = None, 0, 0, []
    t0 = time.monotonic()
    try:
        for d in days:
            if need is not None and res["sessions"] >= need:
                break
            if d > today:
                continue
            s = fo_bhav.status(d, root)
            if s == "file":
                res["sessions"] += 1
                continue
            if s == "missing":
                continue
            while True:
                if last is not None and (wait := pause - (time.monotonic() - last)) > 0:
                    sleep(wait)
                last = time.monotonic()
                res["requests"] += 1
                try:
                    p = fo_bhav.fetch(d, root, client=client, headers=HEADERS)
                except Unpublished:
                    p = None
                except FetchFailed as exc:
                    if isinstance(exc.__cause__, httpx.TimeoutException) and not timeouts:
                        timeouts += 1
                        continue
                    res["stopped"] = f"{d}: {exc}"
                break
            if res["stopped"]:
                break
            if p is not None:
                gap = 0
                res["sessions"] += 1
                res["fetched"] += 1
                res["bytes"] += p.stat().st_size
            elif d < today:
                if d < today - timedelta(days=FINAL_AFTER):
                    if d.weekday() < 5:
                        held.append(d)
                    else:
                        fo_bhav.mark_missing(d, root)
                res["gaps"] += 1
                gap += 1
                if gap >= GAP_LIMIT:
                    res["stopped"] = f"{d}: no file for {GAP_LIMIT} days running"
                    held = []
                    break
        on_disk = fo_bhav.sessions(root=root)
        for d in held:
            if on_disk and on_disk[0] < d < on_disk[-1]:
                fo_bhav.mark_missing(d, root)
    finally:
        if own:
            client.close()
    res["seconds"] = round(time.monotonic() - t0, 1)
    out(f"F&O bhavcopies: {res['sessions']:,} sessions on disk, {res['fetched']:,} new "
        f"({res['bytes'] / 1e6:,.1f} MB), {res['gaps']:,} days without a file; "
        f"{res['requests']:,} requests in {res['seconds']:.1f} s")
    if res["stopped"]:
        out(f"stopped at {res['stopped']}")
        out(RESUME)
    return res


def run(sessions=None, since=None, root=None, client=None, today=None, pause=None,
        out=print) -> dict:
    today = today or today_ist()
    if since is not None:
        days, need = list(since_days(since, today)), None
        todo = plan(days, None, root)
    else:
        days, need = recent_days(today), sessions
        todo = plan(recent_days(today), need, root)
    out(TERMS)
    out(f"about {estimate_mb(todo):,.0f} MB to download: {len(todo):,} weekdays not on disk "
        f"(estimate at {MB_LEGACY} MB a day to 5-Jul-2024, {MB_UDIFF} MB after)")
    return fetch(days, need, root, client, today, pause, out=out)


def add_dir(src, root=None, out=print) -> dict:
    src = Path(src)
    if not src.is_dir():
        raise DataError(f"{src} is not a folder")
    res = {"added": 0, "skipped": 0, "ignored": 0, "refused": {}}
    for p in sorted(src.rglob("*.zip")):
        d = fo_bhav._day_of(p.name)
        if d is None:
            res["ignored"] += 1
        elif fo_bhav.path_for(d, root) is not None:
            res["skipped"] += 1
        else:
            try:
                fo_bhav.add(p, root)
                res["added"] += 1
            except DataError as exc:
                res["refused"][p.name] = str(exc)
    out(f"F&O bhavcopies from {src}: {res['added']:,} added, {res['skipped']:,} already on disk, "
        f"{len(res['refused']):,} refused, {res['ignored']:,} other zips ignored")
    for name, why in sorted(res["refused"].items()):
        out(f"  refused {name}: {why}")
    return res
