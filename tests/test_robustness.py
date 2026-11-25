"""The robustness engine: a model judged on many paths and a counted parameter map,
not on one history and one lucky setting."""

from __future__ import annotations

import itertools
import time
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from shunkan.analytics import stats
from shunkan.backtest import robustness as rb
from shunkan.backtest.engine import BacktestConfig, run_backtest
from shunkan.backtest.result import Trade
from shunkan.script import run_script

CFG = BacktestConfig(allow_short=False)

MODEL = """# hypothesis: fast average above slow average rides the trend
# setting: fast = 10 range 5..20 step 5
# setting: slow = 40 range 30..60 step 10
f = sma(close, fast)
s = sma(close, slow)
long_when(f > s)
exit_when(f <= s)
"""

TREND = """# hypothesis: above a long average in calm volatility
# setting: trend = 200 range 100..300 step 25
# setting: volwin = 20 range 10..40 step 5
# setting: k = 1.0 range 0.8..1.2 step 0.1
avg = sma(close, trend)
vol = stdev(change(close), volwin)
long_when(close > avg * k and vol < sma(vol, 250))
exit_when(close < avg or vol > sma(vol, 250))
"""


def _ohlc(n=1500, seed=0, start="2008-01-01", drift=0.0003, regimes=False):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, 0.011, n)
    if regimes:
        r += 0.004 * np.sign(np.sin(np.arange(n) / 70.0))
    close = 100.0 * np.cumprod(1.0 + r)
    idx = pd.bdate_range(start, periods=n)
    return pd.DataFrame({"open": close, "high": close * 1.004, "low": close * 0.996,
                         "close": close, "volume": 1e6}, index=idx)


def _split(px, cut="2020-01-01"):
    c = pd.Timestamp(cut)
    return px[px.index < c], px[px.index >= c]


# -- the backtest kernel ----------------------------------------------------------------------


def test_kernel_matches_the_engine_on_a_slice():
    px = _ohlc(800, seed=3)
    sig = run_script(MODEL, px).signal
    for a, b in ((0, 800), (120, 500), (400, 800)):
        bt = run_backtest(px.iloc[a:b], sig.iloc[a:b], CFG)
        got = rb._kernel(sig.to_numpy()[None, a:b], px["close"].to_numpy()[a:b])[0]
        np.testing.assert_allclose(got, bt.returns.to_numpy(), atol=1e-15)
        assert rb._sharpe_rows(got[None])[0] == pytest.approx(stats.sharpe(bt.returns), abs=1e-12)
        assert rb._cagr_rows(got[None])[0] == pytest.approx(stats.cagr(bt.equity), abs=1e-12)


# -- grid --------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def long_px():
    return _ohlc(4700, seed=11, start="2008-01-01", regimes=True)


@pytest.fixture(scope="module")
def trend_grid(long_px):
    b, t = _split(long_px)
    return rb.grid(b, t, TREND, "trend", "volwin", {})


def test_grid_shape_and_keys(trend_grid):
    g = trend_grid
    assert g["x"] == "trend" and g["y"] == "volwin"
    assert g["xs"] == list(range(100, 301, 25)) and g["ys"] == list(range(10, 41, 5))
    assert g["cells"] == 9 * 7
    for k in ("build_sharpe", "test_sharpe", "build_cagr", "test_cagr"):
        assert len(g[k]) == 9 and all(len(row) == 7 for row in g[k])
    assert len(g["returns_build"]) == 63
    assert "trend=200,volwin=20" in g["returns_build"]
    assert g["held"] == {"k": 1.0}
    assert len(g["trials"]) == 63
    assert g["trials"][0]["settings"] == {"trend": 100, "volwin": 10, "k": 1.0}


def test_grid_default_cell_reproduces_the_lab_numbers(long_px, trend_grid):
    """The Lab computes the signal on the whole history, then slices it."""
    g = trend_grid
    i, j = g["default"]["i"], g["default"]["j"]
    assert (g["xs"][i], g["ys"][j]) == (200, 20)
    sig = run_script(TREND, long_px).signal
    b, t = _split(long_px)
    bt_b = run_backtest(b, sig.loc[b.index], CFG)
    bt_t = run_backtest(t, sig.loc[t.index], CFG)
    assert g["build_sharpe"][i][j] == pytest.approx(stats.sharpe(bt_b.returns), abs=1e-12)
    assert g["test_sharpe"][i][j] == pytest.approx(stats.sharpe(bt_t.returns), abs=1e-12)
    assert g["test_cagr"][i][j] == pytest.approx(stats.cagr(bt_t.equity), abs=1e-12)
    pd.testing.assert_series_equal(g["returns_build"]["trend=200,volwin=20"], bt_b.returns,
                                   check_names=False)


def test_grid_peak_is_the_build_argmax(trend_grid):
    g = trend_grid
    z = np.array(g["build_sharpe"])
    i, j = np.unravel_index(np.argmax(z), z.shape)
    assert (g["peak"]["i"], g["peak"]["j"]) == (i, j)
    assert g["peak"]["settings"]["trend"] == g["xs"][i]


def test_grid_others_are_held(long_px):
    b, t = _split(long_px)
    g = rb.grid(b, t, TREND, "trend", "volwin", {"k": 1.1})
    assert g["held"] == {"k": 1.1}
    assert g["trials"][5]["settings"]["k"] == 1.1


def test_grid_cap_and_bad_axes(long_px):
    b, t = _split(long_px)
    big = MODEL.replace("5..20 step 5", "1..21 step 1").replace("30..60 step 10", "30..50 step 1")
    with pytest.raises(ValueError, match="400"):
        rb.grid(b, t, big, "fast", "slow", {})
    with pytest.raises(ValueError, match="two different"):
        rb.grid(b, t, MODEL, "fast", "fast", {})
    with pytest.raises(ValueError, match="not a declared setting"):
        rb.grid(b, t, MODEL, "fast", "nope", {})
    with pytest.raises(ValueError, match="held"):
        rb.grid(b, t, MODEL, "fast", "slow", {"fast": 10})


def test_grid_10x9_on_4700_bars_is_fast(long_px):
    code = TREND.replace("100..300 step 25", "75..300 step 25").replace("10..40 step 5", "5..45 step 5")
    b, t = _split(long_px)
    t0 = time.perf_counter()
    g = rb.grid(b, t, code, "trend", "volwin", {})
    took = time.perf_counter() - t0
    assert g["cells"] == 10 * 9
    assert took < 8.0, took


# -- plateau -----------------------------------------------------------------------------------


def _sharpe_grid(rets):
    return np.array([[stats.sharpe(pd.Series(r)) for r in row] for row in rets])


def test_plateau_planted_spike_on_noise_is_the_peak_and_isolated():
    rng = np.random.default_rng(4)
    rets = rng.normal(0.0, 0.01, (9, 7, 1500))
    rets[6, 2] += 0.002
    z = _sharpe_grid(rets)
    i, j = np.unravel_index(np.argmax(z), z.shape)
    assert (i, j) == (6, 2)
    p = rb.plateau(z, i, j)
    assert p["neighbours"] == 8
    assert p["isolated"] is True
    assert p["ratio"] < 0.5


def test_plateau_smooth_bowl_peak_is_not_isolated():
    ii, jj = np.meshgrid(np.arange(9), np.arange(7), indexing="ij")
    z = 1.5 - 0.02 * ((ii - 5) ** 2 + (jj - 4) ** 2)
    i, j = np.unravel_index(np.argmax(z), z.shape)
    p = rb.plateau(z, i, j)
    assert p["isolated"] is False
    assert p["share_positive"] == 1.0 and p["ratio"] > 0.9


def test_plateau_edges_radius_and_nonpositive_peak():
    z = np.arange(12, dtype=float).reshape(3, 4)
    assert rb.plateau(z, 0, 0)["neighbours"] == 3
    assert rb.plateau(z, 1, 1, radius=2)["neighbours"] == 11
    neg = rb.plateau(-np.ones((3, 3)), 1, 1)
    assert neg["ratio"] is None and neg["isolated"] is True
    lone = rb.plateau(np.ones((1, 1)), 0, 0)
    assert lone["neighbours"] == 0 and lone["isolated"] is True


# -- PBO ---------------------------------------------------------------------------------------


def _configs(mat):
    idx = pd.bdate_range("2010-01-01", periods=mat.shape[0])
    return {f"c{k}": pd.Series(mat[:, k], index=idx) for k in range(mat.shape[1])}


def test_pbo_pure_noise_selection_that_must_pay_back_is_overfit():
    """Every config earns exactly zero over the whole sample, so whatever won
    in-sample owes it back out-of-sample: selection is pure overfitting."""
    rng = np.random.default_rng(1)
    m = rng.normal(0.0, 0.01, (2000, 30))
    m -= m.mean(axis=0)
    out = rb.pbo_cscv(_configs(m), s=16)
    assert out["pbo"] > 0.9
    assert out["n_configs"] == 30 and out["s"] == 16 and out["n_splits"] == 12870
    assert len(out["logits"]) == 1000


def test_pbo_plain_noise_sits_near_one_half():
    vals = []
    for seed in range(4):
        m = np.random.default_rng(seed).normal(0.0, 0.01, (1600, 20))
        vals.append(rb.pbo_cscv(_configs(m), s=10)["pbo"])
    assert 0.35 < np.mean(vals) < 0.65


def test_pbo_planted_edge_on_every_block_is_low():
    rng = np.random.default_rng(2)
    m = rng.normal(0.0, 0.01, (2000, 30))
    m[:, 7] += 0.004
    out = rb.pbo_cscv(_configs(m), s=16)
    assert out["pbo"] < 0.2
    assert out["prob_oos_loss"] < 0.05


def test_pbo_verdict_bands_are_the_lab_rule():
    rng = np.random.default_rng(2)
    m = rng.normal(0.0, 0.01, (2000, 30))
    m[:, 7] += 0.004
    assert rb.pbo_cscv(_configs(m), s=16)["verdict"].startswith("unlikely to be overfit")
    m = rng.normal(0.0, 0.01, (2000, 30))
    m -= m.mean(axis=0)
    assert rb.pbo_cscv(_configs(m), s=16)["verdict"].startswith("likely overfit")
    assert rb.pbo_band(0.0) == rb.pbo_band(0.299) == "unlikely to be overfit"
    assert rb.pbo_band(0.3) == rb.pbo_band(0.6) == "near a coin flip"
    assert rb.pbo_band(0.601) == rb.pbo_band(1.0) == "likely overfit"
    assert rb.PBO_PASS == 0.3


def test_pbo_vectorised_matches_a_plain_loop():
    rng = np.random.default_rng(9)
    m = rng.normal(0.0002, 0.01, (600, 7))
    m[:, 3] += 0.0005
    out = rb.pbo_cscv(_configs(m), s=6)
    blocks = np.array_split(m[len(m) % 6:], 6)
    lam = []
    for c in itertools.combinations(range(6), 3):
        tr = np.vstack([blocks[k] for k in c])
        te = np.vstack([blocks[k] for k in range(6) if k not in c])
        sr_is = tr.mean(0) / tr.std(0, ddof=1)
        sr_os = te.mean(0) / te.std(0, ddof=1)
        best = int(np.argmax(sr_is))
        rank = (sr_os < sr_os[best]).sum() + 1
        w = rank / 8
        lam.append(np.log(w / (1 - w)))
    lam = np.array(lam)
    assert out["n_splits"] == 20
    np.testing.assert_allclose(sorted(out["logits"]), sorted(lam), atol=1e-12)
    assert out["pbo"] == pytest.approx((lam <= 0).mean())


def test_pbo_refuses_too_little():
    m = np.random.default_rng(0).normal(0, 0.01, (2000, 1))
    assert rb.pbo_cscv(_configs(m))["pbo"] is None
    short = rb.pbo_cscv(_configs(np.random.default_rng(0).normal(0, 0.01, (150, 5))), s=16)
    assert short["pbo"] is None and "160" in short["reason"]
    with pytest.raises(ValueError, match="even"):
        rb.pbo_cscv(_configs(np.random.default_rng(0).normal(0, 0.01, (500, 5))), s=7)


def test_pbo_s16_with_90_configs_on_4700_rows_is_fast():
    m = np.random.default_rng(5).normal(0.0, 0.01, (4700, 90))
    t0 = time.perf_counter()
    out = rb.pbo_cscv(_configs(m), s=16)
    assert time.perf_counter() - t0 < 3.0
    assert out["n_splits"] == 12870


# -- walk-forward ------------------------------------------------------------------------------


def test_walk_forward_reproduces_the_engine_walk_forward():
    """Same windows as backtest.walkforward (4 windows, 70% train), same sma-cross
    strategy, long/flat. On cold in-sample signals (computed on the train window
    alone, as the old engine does) the search picks the same settings with the
    same in-sample Sharpe, and with those picks the out-of-sample segments match
    to the last digit. The default run differs on purpose: it computes the
    signal once on the whole history (causal, so no look-ahead), so in-sample
    windows start warm instead of sitting flat for their first `slow` bars,
    and a close in-sample race can go the other way."""
    from shunkan.backtest.strategies import get_strategy
    from shunkan.backtest.walkforward import walk_forward as old_wf

    px = _ohlc(2000, seed=21, regimes=True)
    grid = {"fast": [5, 10, 15, 20], "slow": [30, 40, 50, 60]}
    old = old_wf(px, get_strategy("sma_cross"), n_windows=4, train_frac=0.7,
                 config=CFG, param_grid=grid)
    n = len(px)
    wl = n // 5
    tl = int(wl * 0.7 / 0.3)
    wins = [(max(n - (4 - w) * wl - tl, 0), n - (4 - w) * wl, n - (4 - w) * wl,
             n - (4 - w) * wl + wl) for w in range(4)]
    combos = [{"fast": f, "slow": s} for f in grid["fast"] for s in grid["slow"]]
    close = px["close"].to_numpy()
    picks = []
    for (a, b, _, _), o in zip(wins, old.windows):
        cold = rb._signals(MODEL, px.iloc[a:b], combos)
        sr = rb._sharpe_rows(rb._kernel(cold, close[a:b]))
        k = int(np.argmax(sr))
        assert combos[k] == o.best_params
        assert sr[k] == pytest.approx(o.is_sharpe, abs=1e-12)
        picks.append(k)
    got = rb._walk(rb._signals(MODEL, px, combos), close, wins, picks=picks)
    assert len(got) == len(old.windows) == 4
    for g, o in zip(got, old.windows):
        assert g["oos_sharpe"] == pytest.approx(o.oos_sharpe, abs=1e-12)
    stitched = np.concatenate([g["oos"] for g in got])
    assert stats.sharpe(pd.Series(stitched)) == pytest.approx(old.oos_sharpe, abs=1e-12)
    warm = rb._walk(rb._signals(MODEL, px, combos), close, wins)
    assert sum(combos[g["pick"]] == o.best_params for g, o in zip(warm, old.windows)) >= 2


@pytest.fixture(scope="module")
def wf(long_px):
    return rb.walk_forward(long_px, MODEL, "fast", "slow", {})


def test_walk_forward_cluster_table(wf, long_px):
    assert [(r["is_years"], r["oos_months"]) for r in wf["cluster"]] == [
        (2, 6), (2, 12), (3, 6), (3, 12), (4, 6), (4, 12)]
    years = (long_px.index[-1] - long_px.index[0]).days / 365.25
    for r in wf["cluster"]:
        per_year = 12 // r["oos_months"]
        assert abs(r["windows"] - (years - r["is_years"]) * per_year) <= 2
        assert 0.0 <= r["share_profitable"] <= 1.0
        assert 0 <= r["pick_changes"] <= r["windows"] - 1
        assert r["test_windows"] >= 1
    assert wf["anchored"] is False
    assert sum(r["windows"] for r in wf["cluster"]) * 16 == wf["n_backtests"] == len(wf["trials"])


def test_walk_forward_default_pair_windows_and_curve(wf, long_px):
    d = wf["default"]
    assert (d["is_years"], d["oos_months"]) == (3, 12)
    first = d["windows"][0]
    assert first["is_start"] == str(long_px.index[0].date())
    assert first["oos_start"] >= "2011-01-01"
    periods = [w["period"] for w in d["windows"]]
    assert periods[0] == "build" and periods[-1] == "test"
    assert set(periods) <= {"build", "test", "both"}
    eq = d["equity"]
    assert isinstance(eq, pd.Series) and eq.index.is_monotonic_increasing
    assert eq.index[0] >= pd.Timestamp(d["windows"][0]["oos_start"])
    row = next(r for r in wf["cluster"] if (r["is_years"], r["oos_months"]) == (3, 12))
    assert row["oos_sharpe"] == pytest.approx(d["oos_sharpe"])
    for w in d["windows"]:
        assert set(w["pick"]) == {"fast", "slow"}


def test_walk_forward_default_carries_buy_and_hold_on_the_same_dates(wf, long_px):
    d = wf["default"]
    eq, hold = d["equity"], d["hold"]
    assert isinstance(hold, pd.Series) and hold.index.equals(eq.index)
    assert hold.iloc[0] == 1.0
    close = long_px["close"]
    assert hold.iloc[-1] == pytest.approx(close.loc[eq.index[-1]] / close.loc[eq.index[0]], rel=1e-12)
    mid = eq.index[len(eq) // 2]
    assert hold.loc[mid] == pytest.approx(close.loc[mid] / close.loc[eq.index[0]], rel=1e-12)


def test_walk_forward_wfe_definition(wf):
    for r in wf["cluster"]:
        if r["is_ann_return"] > 0:
            assert r["wfe"] == pytest.approx(r["oos_ann_return"] / r["is_ann_return"])
        else:
            assert r["wfe"] is None


def test_walk_forward_anchored_grows_in_sample(long_px):
    a = rb.walk_forward(long_px, MODEL, "fast", "slow", {}, is_years=(3,), oos_months=(12,),
                        anchored=True)
    wins = a["default"]["windows"]
    assert a["anchored"] is True
    assert all(w["is_start"] == str(long_px.index[0].date()) for w in wins)
    assert len(a["cluster"]) == 1


def test_walk_forward_trials_carry_exact_settings(wf):
    t = wf["trials"][0]
    assert set(t) >= {"settings", "sharpe", "is_years", "oos_months", "anchored",
                      "is_start", "is_end"}
    assert set(t["settings"]) == {"fast", "slow"}


# -- trade Monte Carlo -------------------------------------------------------------------------


def _trades(rets):
    d = datetime(2020, 1, 1)
    return [Trade(d, d, 1, 100.0, 100.0 * (1 + r), float(r), 5) for r in rets]


def test_trade_mc_bands_are_ordered_and_skip_drops_trades():
    rets = np.random.default_rng(0).normal(0.004, 0.03, 120)
    out = rb.trade_monte_carlo(_trades(rets), n=2000, skip=0.10, seed=0)
    assert out["n_trades"] == 120 and out["trades_per_path"] == 108
    e = out["equity"]
    assert len(e["p50"]) == 109
    assert all(a <= b <= c for a, b, c in zip(e["p5"], e["p50"], e["p95"]))
    dd = out["max_dd"]
    assert dd["p5"] <= dd["p50"] <= dd["p95"] <= 0
    assert 0.0 <= out["prob_below_start"] <= 1.0
    assert 0.0 <= out["actual_dd_percentile"] <= 100.0
    none = rb.trade_monte_carlo(_trades(rets), n=500, skip=0.0, seed=0)
    assert none["trades_per_path"] == 120


def test_trade_mc_carries_the_actual_path_over_trade_number():
    rets = np.random.default_rng(4).normal(0.004, 0.03, 60)
    out = rb.trade_monte_carlo(_trades(rets), n=300, skip=0.10, seed=0)
    act = out["actual_equity"]
    assert len(act) == 61 and act[0] == 1.0 and len(out["equity"]["p50"]) == 55
    np.testing.assert_allclose(act[1:], np.cumprod(1.0 + rets), rtol=1e-12)
    a = np.array(act)
    assert (a / np.maximum.accumulate(a) - 1.0).min() == pytest.approx(out["actual_max_dd"])
    assert rb.trade_monte_carlo(_trades(rets[:3]))["actual_equity"] is None


def test_trade_mc_is_seeded_and_refuses_too_few():
    rets = np.random.default_rng(0).normal(0.004, 0.03, 50)
    assert rb.trade_monte_carlo(_trades(rets), n=300) == rb.trade_monte_carlo(_trades(rets), n=300)
    assert rb.trade_monte_carlo(_trades(rets[:3]))["prob_below_start"] is None


# -- random entry ------------------------------------------------------------------------------


def test_place_keeps_entries_and_holding_lengths():
    rng = np.random.default_rng(0)
    lengths = np.array([5, 1, 12, 3, 3, 40])
    for _ in range(200):
        pos = rb._place(lengths, 120, rng)
        assert len(pos) == 120
        runs = rb._runs(pos)
        assert sorted(runs[:, 1]) == sorted(lengths)


def test_random_entry_model_sharpe_matches_engine_and_counts():
    px = _ohlc(1500, seed=8, regimes=True)
    sig = run_script(MODEL, px).signal
    bt = run_backtest(px, sig, CFG)
    out = rb.random_entry(px, bt.positions, n=400, seed=1)
    assert out["model_sharpe"] == pytest.approx(stats.sharpe(bt.returns), abs=1e-12)
    assert out["n_entries"] == len(bt.trades)
    assert len(out["null_sharpes"]) == 400
    assert 0 < out["p"] <= 1 and 0 <= out["percentile"] <= 100


def test_random_entry_planted_timing_beats_random_placement():
    px = _ohlc(1500, seed=8)
    bar = px["close"].pct_change().fillna(0.0)
    oracle = (bar.shift(-1) > 0).astype(float).shift(1).fillna(0.0)
    out = rb.random_entry(px, oracle, n=300, seed=0)
    assert out["p"] < 0.01


# -- jitter ------------------------------------------------------------------------------------


def test_jitter_respects_ints_and_ranges(long_px):
    b, t = _split(long_px)
    out = rb.jitter(b, t, TREND, {"trend": 290}, pct=0.10, n=30, seed=0)
    assert out["n"] == 30 and 20 <= out["distinct"] == len(out["draws"]) == len(out["trials"]) <= 30
    for d in out["draws"]:
        s = d["settings"]
        assert isinstance(s["trend"], int) and 261 <= s["trend"] <= 300
        assert isinstance(s["volwin"], int) and 18 <= s["volwin"] <= 22
        assert isinstance(s["k"], float) and 0.8 <= s["k"] <= 1.2
        assert round(s["k"], 1) == s["k"]
    assert len({d["settings"]["trend"] for d in out["draws"]}) > 5
    q = out["test"]
    assert q["min"] <= q["median"] <= q["max"]
    assert 0.0 <= q["share_positive"] <= 1.0


COARSE = """# hypothesis: a fast average above a slow one keeps rising
# setting: fast = 3 range 2..4 step 1
# setting: slow = 4 range 2..6 step 1
long_when(sma(close, fast) > sma(close, slow))
exit_when(sma(close, fast) < sma(close, slow))
"""


def test_jitter_moves_every_draw_and_scores_each_version_once(long_px):
    b, t = _split(long_px)
    out = rb.jitter(b, t, COARSE, {}, pct=0.10, n=50, seed=0)
    start = out["start"]
    keys = [tuple(sorted(d["settings"].items())) for d in out["draws"]]
    assert out["n"] == 50 and out["distinct"] == len(keys) == len(set(keys)) == len(out["trials"])
    assert 1 <= out["distinct"] <= 8
    for d in out["draws"]:
        s = d["settings"]
        assert s != start and 2 <= s["fast"] <= 4 and 3 <= s["slow"] <= 5
        assert max(abs(s[k] - start[k]) for k in s) >= 1


def test_jitter_moves_a_float_by_at_least_one_step(long_px):
    b, t = _split(long_px)
    code = ("# hypothesis: up days follow up days\n# setting: k = 0.0 range -0.5..0.5 step 0.1\n"
            "long_when(change(close) > k / 100)\nexit_when(change(close) < k / 100)\n")
    out = rb.jitter(b, t, code, {}, pct=0.10, n=20, seed=0)
    assert out["distinct"] >= 1
    for d in out["draws"]:
        assert abs(d["settings"]["k"]) >= 0.1 - 1e-9 and -0.5 <= d["settings"]["k"] <= 0.5


def test_jitter_with_nothing_to_move(long_px):
    b, t = _split(long_px)
    code = ("# hypothesis: closes above the average keep rising\n# setting: n = 50 range 50..50 step 10\n"
            "long_when(close > sma(close, n))\nexit_when(close < sma(close, n))\n")
    out = rb.jitter(b, t, code, {}, n=20)
    assert out["distinct"] == 0 and out["draws"] == [] and out["trials"] == []
    assert out["test"] is None and out["build"] is None


def test_jitter_needs_settings(long_px):
    b, t = _split(long_px)
    with pytest.raises(ValueError, match="no settings"):
        rb.jitter(b, t, "long_when(close > sma(close, 20))", {})


# -- funnel ------------------------------------------------------------------------------------


def test_funnel_survival_stops_at_the_first_failure():
    f = rb.funnel([("hypothesis", True, "written"), ("beats hold", True, "0.9 > 0.6"),
                   ("DSR", False, "0.42"), ("PBO", True, "0.2"), ("WFE", None, "too short")])
    assert [s["status"] for s in f] == ["pass", "pass", "fail", "pass", "n/a"]
    assert [s["survives"] for s in f] == [True, True, False, False, False]
    assert f[0] == {"step": "hypothesis", "passed": True, "status": "pass",
                    "detail": "written", "survives": True}


def test_funnel_unmeasured_step_does_not_pass():
    f = rb.funnel([("a", True, ""), ("b", None, "not enough data"), ("c", True, "")])
    assert [s["survives"] for s in f] == [True, False, False]


# -- shared signals ----------------------------------------------------------------------------


def _examples():
    from importlib import resources

    d = resources.files("shunkan.lab").joinpath("examples")
    return {p.name: p.read_text() for p in d.iterdir() if p.name.endswith(".shn")}


def _same(a, b, path="$"):
    """Exact equality through dicts, lists, arrays and pandas objects; NaN equals NaN."""
    if isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        for k in a:
            _same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)):
        assert type(a) is type(b) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            _same(x, y, f"{path}[{i}]")
    elif isinstance(a, (pd.Series, pd.DataFrame)):
        assert a.equals(b) and a.index.equals(b.index), path
    elif isinstance(a, np.ndarray):
        assert a.dtype == b.dtype and np.array_equal(a, b, equal_nan=True), path
    elif isinstance(a, float) and np.isnan(a):
        assert isinstance(b, float) and np.isnan(b), path
    else:
        assert a == b and type(a) is type(b), f"{path}: {a!r} != {b!r}"


def test_memoised_indicators_give_bit_identical_signals_with_fewer_calls():
    from shunkan.script.engine import Memo

    px = _ohlc(1200, seed=4)
    for name, code in _examples().items():
        decl = rb.declared_settings(code)
        combos = ([dict(zip([d["name"] for d in decl], v))
                   for v in itertools.product(*[d["values"][:4] for d in decl])] or [{}])
        memo = Memo(px)
        for c in combos:
            got = run_script(code, px, settings=c, memo=memo).signal
            want = run_script(code, px, settings=c).signal
            assert got.dtype == want.dtype and got.index.equals(want.index), name
            assert np.array_equal(got.to_numpy(), want.to_numpy()), name
        assert memo.hits + memo.misses > 0 and (len(combos) == 1 or memo.hits > 0), name


def test_memo_belongs_to_one_frame():
    from shunkan.script.engine import Memo

    px = _ohlc(300, seed=1)
    memo = Memo(px)
    run_script(MODEL, px, memo=memo)
    with pytest.raises(ValueError, match="frame"):
        run_script(MODEL, px.copy(), memo=memo)


def test_shared_signals_leave_grid_walk_forward_and_jitter_unchanged(long_px):
    b, t = _split(long_px)
    for code, x, y in ((TREND, "trend", "volwin"), (_examples()["02_donchian.shn"], "entry", "exit")):
        cache = rb.Signals(code, long_px)
        _same(rb.grid(b, t, code, x, y, {}), rb.grid(b, t, code, x, y, {}, cache=cache))
        for kw in ({}, {"is_years": (3,), "oos_months": (12,), "anchored": True}):
            _same(rb.walk_forward(long_px, code, x, y, {}, **kw),
                  rb.walk_forward(long_px, code, x, y, {}, cache=cache, **kw))
        _same(rb.jitter(b, t, code, {}), rb.jitter(b, t, code, {}, cache=cache))
        cells = len(rb.declared_settings(code)[0]["values"]) * len(rb.declared_settings(code)[1]["values"])
        assert cache.computed <= cells + 50


def test_shared_signals_ignore_a_different_history(long_px):
    b, t = _split(long_px)
    other = _ohlc(4700, seed=12, start="2008-01-01")
    cache = rb.Signals(TREND, other)
    _same(rb.grid(b, t, TREND, "trend", "volwin", {}),
          rb.grid(b, t, TREND, "trend", "volwin", {}, cache=cache))
    assert cache.computed == 0


# -- random entries by prefix sums -------------------------------------------------------------


def _dense_nulls(px, positions, n, seed, periods=252):
    """The random-entry null as first written: every draw a full position row."""
    close = px["close"].to_numpy(dtype=np.float64)
    pos = (positions.reindex(px.index).fillna(0.0).to_numpy(dtype=np.float64) > 0).astype(float)
    bar = np.zeros(len(close))
    bar[1:] = close[1:] / close[:-1] - 1.0
    runs = rb._runs(pos)
    rng = np.random.default_rng(seed)
    sims = np.vstack([rb._place(runs[:, 1], len(pos), rng) for _ in range(n)])
    r = sims * bar - np.abs(np.diff(sims, axis=-1, prepend=0.0)) * rb.COST
    return rb._sharpe_rows(r, periods)


@pytest.mark.parametrize("seed,n,periods", [(0, 300, 252), (3, 200, 365), (8, 150, 252)])
def test_random_entry_by_prefix_sums_matches_the_dense_draws(seed, n, periods):
    px = _ohlc(2500, seed=seed, regimes=True)
    sig = run_script(MODEL, px).signal
    pos = run_backtest(px, sig, CFG).positions
    if seed == 8:
        pos.iloc[-30:] = 1.0
    out = rb.random_entry(px, pos, n=n, seed=seed, periods=periods)
    want = _dense_nulls(px, pos, n, seed, periods)
    got = np.array(out["null_sharpes"])
    assert np.max(np.abs(got - want)) < 1e-12
    model = out["model_sharpe"]
    assert out["p"] == float((np.sum(want >= model) + 1) / (n + 1))
    assert out["percentile"] == float((want < model).mean() * 100.0)


def test_random_entry_memory_does_not_grow_with_draws_times_bars():
    import tracemalloc

    px = _ohlc(200_000, seed=2, start="1990-01-01")
    pos = run_backtest(px, run_script(MODEL, px).signal, CFG).positions
    tracemalloc.start()
    out = rb.random_entry(px, pos, n=1000, seed=0)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert len(out["null_sharpes"]) == 1000 and peak < 200 * 2**20
