import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from shunkan.backtest.trials import TrialLedger
from shunkan.lab import Lab
from shunkan.lab.audit import audit
from shunkan.markets import resolve, rules
from shunkan.server import api
from shunkan.store import HistoryArchive


def _frame(market, start, end, seed=5):
    days = rules.sessions(market, start, end)
    rng = np.random.default_rng(seed)
    c = 1000 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, len(days))))
    return pd.DataFrame({"date": days, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": 1e5, "source": "yahoo", "captured_at": "2026-11-20T10:00:00+00:00"})


def _set(df, day, close):
    i = df.index[df["date"] == pd.Timestamp(day)][0]
    df.loc[i, ["open", "high", "low", "close"]] = close
    return i


def test_known_bad_prints_are_found():
    df = _frame("NSE", "2019-01-01", "2026-11-20")
    base = df.loc[df["date"] == "2026-03-25", "close"].iloc[0]
    _set(df, "2026-03-27", base * 93)
    a = audit(resolve("INFY"), df)
    s = {x["date"]: x for x in a["spikes"]["list"]}
    assert s["2026-03-27"]["times"] > 90 and s["2026-03-27"]["reverts_next_day"]
    r = _frame("NSE", "2019-01-01", "2026-11-20", seed=6)
    prev = r.loc[r["date"] == "2023-07-27", "close"].iloc[0]
    _set(r, "2023-07-28", prev * 4.375)
    hit = audit(resolve("RELIANCE"), r)["spikes"]["list"][0]
    assert hit["date"] == "2023-07-28" and round(hit["times"], 3) == 4.375


def test_ongc_style_swings_before_the_calendar_are_still_spikes():
    days = pd.bdate_range("1999-01-04", "1999-12-31")
    c = pd.Series(100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.01, len(days)))))
    c.iloc[40] = c.iloc[39] * 1.5
    c.iloc[200] = c.iloc[199] * 0.5
    df = pd.DataFrame({"date": days, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                       "volume": 1.0, "source": "yahoo", "captured_at": "x"})
    a = audit(resolve("ONGC"), df)
    assert {x["date"] for x in a["spikes"]["list"]} >= {str(days[40].date()), str(days[200].date())}
    assert a["gaps"]["weekdays_before_calendar"]["count"] == 0
    assert a["gaps"]["sessions_expected"] == 0


def test_gaps_holiday_rows_broken_bars_stale_runs_and_seams():
    df = _frame("NSE", "2025-01-01", "2026-06-30")
    df = df[df["date"] != "2025-06-10"].reset_index(drop=True)
    extra = df.iloc[[0]].assign(date=pd.Timestamp("2026-05-01"))
    df = pd.concat([df, extra]).sort_values("date").reset_index(drop=True)
    i = _set(df, "2025-08-01", df.loc[df["date"] == "2025-07-31", "close"].iloc[0])
    for k in (1, 2, 3):
        df.loc[i + k, ["open", "high", "low", "close"]] = df.loc[i, "close"]
    j = df.index[df["date"] == "2025-09-02"][0]
    df.loc[j, "high"] = df.loc[j, "low"] * 0.9
    df.loc[df["date"] >= "2026-01-01", "captured_at"] = "2026-11-22T10:00:00+00:00"
    a = audit(resolve("RELIANCE"), df)
    assert a["gaps"]["missing"] == 1 and a["gaps"]["list"][0]["from"] == "2025-06-10"
    assert a["off_calendar_rows"]["list"] == [{"date": "2026-05-01", "closed": "Maharashtra Day"}]
    assert {"high below low", "open or close outside high-low"} <= set(a["broken_ohlc"]["list"][0]["why"])
    assert a["stale"]["list"][0] == {"from": "2025-07-31", "to": "2025-08-06", "days": 5,
                                     "close": a["stale"]["list"][0]["close"], "flat_bars": 4}
    assert a["seams"]["count"] == 1 and a["seams"]["list"][0]["date"] == "2026-01-01"
    assert a["source"]["captures"] == 2 and a["source"]["fetched_last"].startswith("2026-11-22")
    assert "1 missing sessions" in a["verdict"]


def test_us_series_is_judged_on_the_nyse_calendar():
    df = _frame("US", "2024-01-02", "2025-12-31")
    assert audit(resolve("^GSPC"), df)["verdict"] == "clean against every check"
    df = pd.concat([df, df.iloc[[0]].assign(date=pd.Timestamp("2025-01-09"))])
    a = audit(resolve("^GSPC"), df)
    assert a["off_calendar_rows"]["list"][0]["closed"] == "President Carter mourning"
    assert audit(resolve("BTC-USD"), df)["gaps"] == {"judged": False, "note": "no trading calendar for CRYPTO"}


def test_lab_audit_reads_the_store_and_the_api_serves_it(tmp_path):
    archive = HistoryArchive(tmp_path / "store")
    df = _frame("NSE", "2024-01-01", "2026-11-20").set_index("date")
    archive.upsert("NSE:RELIANCE", df[["open", "high", "low", "close", "volume"]], "test-feed")
    lab = Lab(tmp_path / "lab", None, TrialLedger(tmp_path / "t.json"), archive)
    a = lab.audit("RELIANCE")
    assert a["instrument"] == "NSE:RELIANCE" and a["source"]["sources"] == {"test-feed": len(df)}
    body = TestClient(api.create_app(plugins=[])).get("/api/lab/audit/NIFTY").json()
    assert body["instrument"] == "NSE:NIFTY" and "spikes" in body and body["synthetic"] is True
