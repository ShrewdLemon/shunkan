import numpy as np
import pandas as pd
import pytest

from shunkan.backtest.trials import TrialLedger
from shunkan.lab import Lab
from shunkan.lab import tradable as tr
from shunkan.store import HistoryArchive

EXPIRIES = pd.to_datetime(["2024-01-25", "2024-02-29", "2024-03-27", "2024-04-25", "2024-05-30",
                           "2024-06-27", "2024-07-25", "2024-08-29", "2024-09-26"])


def _spot(days, seed=4):
    rng = np.random.default_rng(seed)
    return pd.Series(20000 * np.exp(np.cumsum(rng.normal(0.0004, 0.009, len(days)))), index=days)


def _store(root, redate=True):
    """Three live monthly NIFTY futures a day at spot x (1 + 0.6% a month to
    expiry). The March contract is listed as 28-Mar until 29-Feb, then NSE
    re-dates it to 27-Mar (as in 2024 for BANKNIFTY)."""
    days = pd.bdate_range("2024-01-01", "2024-07-31")
    spot = _spot(days)
    rows = []
    for d in days:
        live = [e for e in EXPIRIES if e >= d][:3]
        for e in live:
            label = pd.Timestamp("2024-03-28") if redate and e == EXPIRIES[2] and d <= pd.Timestamp(
                "2024-02-29") else e
            px = spot[d] * (1 + 0.006 * (e - d).days / 30)
            rows.append({"date": d, "kind": "FUTIDX", "symbol": "NIFTY", "expiry": label,
                         "strike": 0.0, "right": None, "open": px, "high": px * 1.002,
                         "low": px * 0.998, "close": px, "settle": px, "contracts": 1000, "oi": 1,
                         "oi_change": 0, "underlying": spot[d], "lot": 25.0, "expiry_actual": label})
    df = pd.DataFrame(rows)
    for key, g in df.groupby(df["date"].dt.strftime("%Y-%m")):
        p = root / "fo_bhav" / "typed" / key[:4] / f"{key}.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        g.to_parquet(p)
    return days, spot


def test_continuous_rolls_before_expiry_and_keeps_each_contracts_returns(tmp_path):
    days, spot = _store(tmp_path)
    rows = tr.futures_rows("NIFTY", tmp_path)
    df, rolls, info = tr.continuous(rows, roll_days=2)
    assert [str(d.date()) for d in rolls[:3]] == ["2024-01-23", "2024-02-27", "2024-03-25"]
    assert info["rolls"] == len(rolls) == 7 and info["followed_redated"] == 1
    assert df.loc["2024-02-28", "expiry"] == pd.Timestamp("2024-03-28")
    assert df.loc["2024-03-01", "expiry"] == pd.Timestamp("2024-03-27")
    held = rows.set_index(["date", "expiry"])["px"]
    for d0, d1 in zip(df.index[:-1], df.index[1:]):
        e = df.loc[d1, "expiry"]
        before = e if d0 in rolls else df.loc[d0, "expiry"]
        own = held[(d1, e)] / held[(d0, before)] - 1
        assert df.loc[d1, "close"] / df.loc[d0, "close"] - 1 == pytest.approx(own, abs=1e-12)
    assert df["close"].iloc[-1] == pytest.approx(held[(df.index[-1], df["expiry"].iloc[-1])])


def test_block_books_each_roll_as_a_trade_and_sits_beside_the_index(tmp_path):
    days, spot = _store(tmp_path / "store")
    idx = pd.DataFrame({"open": spot, "high": spot * 1.01, "low": spot * 0.99, "close": spot,
                        "volume": 1.0}, index=days)

    class Feed:
        history_source = "test"

        def history(self, symbol, period="1y", interval="1d"):
            return idx

    lab = Lab(tmp_path / "lab", Feed(), TrialLedger(tmp_path / "t.json"),
              HistoryArchive(tmp_path / "store"))
    from shunkan.markets import resolve

    sig = pd.Series(1.0, index=days)
    test = days[days >= "2024-02-01"]
    a = tr.block(lab, resolve("NIFTY"), sig, test, {"sharpe": 1.0}, {"sharpe": 0.5},
                 pd.Timestamp("2024-02-01"), "flat", None)
    assert a["available"] and a["instrument"] == "NFO:NIFTY" and a["rolls"] == 6
    assert a["gate"] == tr.GATE_NOTE and a["index_test"]["sharpe"] == 1.0
    df, rolls, _ = tr.continuous(tr.futures_rows("NIFTY", tmp_path / "store"))
    px = df.loc[test, "close"]
    ret = px.pct_change().fillna(0.0).to_numpy().copy()
    ret[:2] = 0.0
    ret[2] -= 0.001
    for r in rolls:
        if r in px.index and px.index.get_loc(r) >= 2:
            ret[px.index.get_loc(r) + 1] -= 0.002
    assert 1 + a["test"]["total_return"] == pytest.approx(np.prod(1 + ret), rel=1e-12)
    m = tr.block(lab, resolve("NIFTY"), sig, test, {}, {}, pd.Timestamp("2024-02-01"), "market", None)
    assert m["costs"]["preset"] == "market" and m["test"]["total_return"] > a["test"]["total_return"]
    assert tr.block(lab, resolve("RELIANCE"), sig, test, {}, {}, test[0], "flat", None)["same_as_series"]
    vix = tr.block(lab, resolve("INDIAVIX"), sig, test, {}, {}, test[0], "flat", None)
    assert vix["available"] is False


def test_lab_run_carries_the_tradable_block(tmp_path):
    days, spot = _store(tmp_path / "store", redate=False)
    idx = pd.DataFrame({"open": spot, "high": spot, "low": spot, "close": spot, "volume": 1.0},
                       index=days)
    long_idx = pd.concat([pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0 *
                                        np.exp(np.linspace(0, 1, 900)), "volume": 1.0},
                                       index=pd.bdate_range(end="2023-12-29", periods=900)), idx])

    class Feed:
        history_source = "test"

        def history(self, symbol, period="1y", interval="1d"):
            if "SPY" in symbol:
                raise RuntimeError("no SPY here")
            return long_idx

    lab = Lab(tmp_path / "lab", Feed(), TrialLedger(tmp_path / "t.json"),
              HistoryArchive(tmp_path / "store"))
    r = lab.run("05_golden_cross", ("NIFTY",), split="2024-01-02")[0]
    t = r["tradable"]
    assert t["available"] and t["instrument"] == "NFO:NIFTY" and t["rolls"] >= 5
    assert t["index_test"]["sharpe"] == r["test"]["sharpe"]
    assert r["tradable_equity"] and lab.ledger.count("NIFTY") == 1
    g = lab.run("05_golden_cross", ("^GSPC",), split="2024-01-02")[0]
    assert g["tradable"]["instrument"] == "US:SPY" and g["tradable"]["available"] is False
