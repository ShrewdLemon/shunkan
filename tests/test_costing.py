import numpy as np
import pandas as pd
import pytest

from shunkan.backtest import robustness as rb
from shunkan.backtest.engine import BacktestConfig, run_backtest
from shunkan.lab import costing
from shunkan.lab.costing import Charges, model_for
from shunkan.markets import resolve


def _bps(sym, day, price=100.0, **settings):
    return costing.day_rates(model_for(resolve(sym), settings=settings), day, price)


def test_india_index_is_charged_as_its_future_on_its_own_date():
    m = model_for(resolve("NIFTY"))
    assert m.kind == "india_futures" and "NFO:NIFTY" in m.name
    a, b = _bps("NIFTY", "2023-06-15"), _bps("NIFTY", "2026-05-15")
    assert a["parts"]["stt"] == pytest.approx((0.0, 1.25))
    assert b["parts"]["stt"] == pytest.approx((0.0, 5.0))
    assert a["parts"]["stamp"] == pytest.approx((0.2, 0.0))
    assert a["parts"]["exchange"] == pytest.approx((0.19, 0.19))
    assert b["parts"]["exchange"] == pytest.approx((0.18299, 0.18299))
    assert a["parts"]["brokerage"] == pytest.approx((0.2, 0.2))
    gst = 0.18 * (0.19 + 0.01 + 0.01 + 0.2)
    assert a["parts"]["gst"][0] == pytest.approx(gst)
    assert a["sell_bps"] == pytest.approx(5 + 1.25 + 0.19 + 0.01 + 0.01 + 0.2 + gst)


def test_waiver_and_unsourced_days():
    fin = _bps("NFO:FINNIFTY", "2022-06-01")
    assert fin["parts"]["exchange"] == (0.0, 0.0)
    assert _bps("NFO:FINNIFTY", "2023-06-01")["parts"]["exchange"] == pytest.approx((0.19, 0.19))
    t = model_for(resolve("NIFTY")).table(pd.bdate_range("2018-10-01", "2019-06-28"))
    assert t["periods"][0]["unsourced"] and t["periods"][0]["to"] == "2018-12-31"
    assert t["periods"][-1]["unsourced"] == ["stamp:index_futures"]


def test_india_stock_delivery_or_intraday():
    d = _bps("RELIANCE", "2024-12-02")
    assert d["parts"]["stt"] == pytest.approx((10.0, 10.0))
    assert d["parts"]["stamp"] == pytest.approx((1.5, 0.0))
    assert d["parts"]["exchange"] == pytest.approx((0.297, 0.297))
    i = _bps("RELIANCE", "2024-12-02", equity="intraday")
    assert i["parts"]["stt"] == pytest.approx((0.0, 2.5))
    assert i["parts"]["brokerage"] == pytest.approx((0.2, 0.2))
    with pytest.raises(ValueError):
        model_for(resolve("RELIANCE"), settings={"equity": "swing"})


def test_us_section_31_by_charge_date_and_taf():
    assert _bps("US:SPY", "2025-06-10", 500)["parts"]["sec31"] == (0.0, 0.0)
    assert _bps("US:SPY", "2026-05-12", 500)["parts"]["sec31"][1] == pytest.approx(0.206)
    idx = pd.DatetimeIndex(["2024-05-23", "2024-05-24", "2024-05-28", "2026-04-02", "2025-05-12",
                            "2025-05-13"])
    assert [str(d.date()) for d in costing.charge_dates(idx)] == [
        "2024-05-28", "2024-05-29", "2024-05-29", "2026-04-06", "2025-05-13", "2025-05-14"]
    assert _bps("US:SPY", "2025-05-12", 500)["parts"]["sec31"][1] == pytest.approx(0.278)
    assert _bps("US:SPY", "2025-05-13", 500)["parts"]["sec31"][1] == 0.0
    assert _bps("US:SPY", "2026-04-02", 500)["parts"]["sec31"][1] == pytest.approx(0.206)
    taf = _bps("US:SPY", "2025-06-10", 500)["parts"]["taf"][1]
    assert taf == pytest.approx(0.000166 / 500 * 1e4)
    capped = _bps("US:SPY", "2025-06-10", 0.5)["parts"]["taf"][1]
    assert capped == pytest.approx(8.30 / 1e6 * 1e4)
    assert _bps("US:SPY", "2026-11-02", 500)["parts"]["taf"][1] == 0.0
    assert _bps("US:SPY", "2025-06-10", 500, commission=10)["parts"]["commission"] == (0.1, 0.1)
    g = model_for(resolve("^GSPC"))
    assert g.kind == "us" and any("US:SPY" in n for n in g.notes)


def test_other_markets_take_the_stated_bps():
    m = model_for(resolve("BTC-USD"), settings={"bps": 7})
    assert m.kind == "stated" and "7 bps" in m.name
    assert costing.day_rates(m, "2025-01-01")["buy_bps"] == pytest.approx(7.0)
    assert model_for(resolve("FX:EURUSD")).kind == "stated"
    flat = model_for(resolve("NIFTY"), "flat")
    assert flat.flat and flat.charges(pd.bdate_range("2024-01-01", periods=5)) is None
    with pytest.raises(ValueError):
        model_for(resolve("NIFTY"), "cheap")


def _bars(n=400, seed=3):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2023-01-02", periods=n)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
    return pd.DataFrame({"close": c}, index=idx)


class Fixed:
    flat = False

    def __init__(self, buy, sell, roll=None):
        self.b, self.s, self.r = buy, sell, roll

    def charges(self, index, close=None):
        n = len(index)
        r = None if self.r is None else np.asarray(self.r)[:n]
        return Charges(np.full(n, self.b), np.full(n, self.s), r)


def test_engine_charges_each_side_on_its_fill_date():
    px = _bars()
    sig = pd.Series(0.0, index=px.index)
    sig.iloc[10:50] = 1.0
    res = run_backtest(px, sig, BacktestConfig(allow_short=False, costs=Fixed(0.001, 0.003)))
    t = res.trades[0]
    gross = t.exit_price / t.entry_price - 1
    assert t.return_pct == pytest.approx(gross - 0.004)
    flat = run_backtest(px, sig, BacktestConfig(allow_short=False, commission=0.001, slippage=0.001))
    assert np.allclose(run_backtest(px, sig, BacktestConfig(allow_short=False,
                                                            costs=Fixed(0.002, 0.002))).returns,
                       flat.returns, atol=1e-15)
    rolled = np.zeros(len(px))
    rolled[30] = 0.01
    r2 = run_backtest(px, sig, BacktestConfig(allow_short=False, costs=Fixed(0.001, 0.003, rolled)))
    assert r2.trades[0].return_pct == pytest.approx(gross - 0.004 - 0.01)
    assert (r2.returns - res.returns).sum() == pytest.approx(-0.01)


def test_robustness_kernel_matches_the_engine_with_dated_charges():
    px = _bars()
    buy = np.linspace(0.0005, 0.0015, len(px))
    sell = np.linspace(0.002, 0.0008, len(px))
    sig = pd.Series(0.0, index=px.index)
    sig.iloc[20:90] = 1.0
    sig.iloc[150:260] = 1.0

    class Ramp:
        flat = False

        def charges(self, index, close=None):
            a = px.index.get_indexer(index)
            return Charges(buy[a], sell[a])

    eng = run_backtest(px, sig, BacktestConfig(allow_short=False, costs=Ramp())).returns.to_numpy()
    ker = rb._kernel(sig.to_numpy()[None], px["close"].to_numpy(), Charges(buy, sell))[0]
    assert np.allclose(eng, ker, atol=1e-15)
    sub = rb._kernel(sig.to_numpy()[None, 100:], px["close"].to_numpy()[100:],
                     rb._cut(Charges(buy, sell), 100, len(px)))[0]
    eng2 = run_backtest(px.iloc[100:], sig.iloc[100:],
                        BacktestConfig(allow_short=False, costs=Ramp())).returns.to_numpy()
    assert np.allclose(sub, eng2, atol=1e-15)


def test_random_entry_with_charges_equals_the_flat_path_at_a_constant_rate():
    px = _bars(600)
    pos = pd.Series(0.0, index=px.index)
    pos.iloc[30:80] = 1.0
    pos.iloc[200:260] = 1.0
    c = np.full(len(px), rb.COST)
    a = rb.random_entry(px, pos, n=200, seed=1)
    b = rb.random_entry(px, pos, n=200, seed=1, cost=Charges(c, c))
    assert b["model_sharpe"] == pytest.approx(a["model_sharpe"], abs=1e-12)
    assert np.allclose(a["null_sharpes"], b["null_sharpes"], atol=1e-10)
    assert a["p"] == b["p"]


def test_lab_result_names_its_cost_table_and_flat_is_another_trial(tmp_path):
    from shunkan.backtest.trials import TrialLedger
    from shunkan.data.provider import SyntheticProvider
    from shunkan.lab import Lab
    from shunkan.store import HistoryArchive

    lab = Lab(tmp_path / "lab", SyntheticProvider(), TrialLedger(tmp_path / "t.json"),
              HistoryArchive(tmp_path / "store"))
    market = lab.run("05_golden_cross", ("NIFTY",))[0]
    flat = lab.run("05_golden_cross", ("NIFTY",), costs="flat")[0]
    assert market["costs"]["preset"] == "market" and "NFO:NIFTY" in market["costs"]["name"]
    assert flat["costs"]["name"] == costing.FLAT_NAME
    assert market["trials"]["n"] == 1 and flat["trials"]["n"] == 2
    p = market["costs"]["periods"]
    assert p[-1]["sell_bps"] > p[0]["sell_bps"]
    assert {r["mult"] for r in market["cost_stress"]} == {0, 1, 2, 3}
    us = lab.run("05_golden_cross", ("^GSPC",))[0]
    assert us["costs"]["market"] == "US"
    t = lab.cost_table("NIFTY")
    assert t["periods"] and t["instrument"] == "NSE:NIFTY"
    with pytest.raises(ValueError):
        lab.run("05_golden_cross", ("NIFTY",), costs="cheap")
