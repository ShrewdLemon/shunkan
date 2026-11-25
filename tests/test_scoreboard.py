"""Scoreboard statistics the Lab shows next to every model.

Each one is a number a reader would otherwise have to take on trust: how
wide the Sharpe really is, how long the money sat under water, whether five
trades carried the whole result, what the costs do to it, and how much the
best of a search beats a search over noise.
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from shunkan.backtest import scoreboard as sb
from shunkan.backtest.engine import BacktestConfig
from shunkan.backtest.result import Trade
from shunkan.backtest.validate import _dsr_from_moments, deflated_sharpe, permutation_test, sharpe


# -- deflated Sharpe from moments ----------------------------------------------


def test_dsr_reproduces_bailey_lopez_de_prado_2014_example_sr0_0_1132_dsr_0_9004():
    """Bailey & Lopez de Prado (2014), "The Deflated Sharpe Ratio", JPM 40(5),
    numerical example: annualised SR 2.5, T=1250 daily, skew -3, kurtosis 10,
    N=100 trials, V[SR_n]=1/2, de-annualised by sqrt(250). The paper prints
    SR0 ~ 0.1132 per period and DSR ~ 0.9004."""
    em, dsr = _dsr_from_moments(2.5, 1250, -3.0, 10.0, 100, math.sqrt(0.5), periods=250)
    assert em / math.sqrt(250) == pytest.approx(0.1132, abs=1e-4)
    assert dsr == pytest.approx(0.90, abs=0.01)
    assert dsr == pytest.approx(0.9004, abs=1e-3)


def test_dsr_gaussian_variant_from_the_same_example_0_9505_at_88_trials():
    """Same example, normal returns (skew 0, kurtosis 3): DSR 0.9505 at N=88."""
    _, dsr = _dsr_from_moments(2.5, 1250, 0.0, 3.0, 88, math.sqrt(0.5), periods=250)
    assert dsr == pytest.approx(0.9505, abs=1e-3)


def test_deflated_sharpe_is_the_moment_form_on_the_series():
    r = pd.Series(np.random.default_rng(5).normal(0.001, 0.01, 800))
    d = deflated_sharpe(r, n_trials=40, trial_sharpe_std=0.7)
    em, dsr = _dsr_from_moments(d.observed_sharpe, d.n_obs, d.skew, d.kurtosis, 40, 0.7)
    assert em == d.expected_max_sharpe
    assert dsr == d.deflated


def test_dsr_single_trial_and_default_spread():
    em1, _ = _dsr_from_moments(1.0, 500, 0.0, 3.0, 1, None)
    assert em1 == 0.0
    em_none, _ = _dsr_from_moments(1.0, 500, 0.0, 3.0, 50, None)
    em_one, _ = _dsr_from_moments(1.0, 500, 0.0, 3.0, 50, 1.0)
    assert em_none == em_one


# -- Sharpe confidence interval -------------------------------------------------


def _scaled(z, mu=0.1, sigma=0.01):
    z = (z - z.mean()) / z.std(ddof=1)
    return pd.Series(mu * sigma + sigma * z)


def test_sharpe_ci_contains_the_point_estimate():
    r = pd.Series(np.random.default_rng(1).normal(0.0005, 0.01, 1000))
    lo, hi = sb.sharpe_ci(r)
    assert lo < sharpe(r.values) < hi


def test_sharpe_ci_widens_with_fat_tails():
    """Same mean, same sd, same Sharpe; only the tails differ."""
    rng = np.random.default_rng(2)
    normal = rng.normal(size=1000)
    t = rng.standard_t(3, size=500)
    fat = np.concatenate([t, -t])
    a, b = _scaled(normal), _scaled(fat)
    assert sharpe(a.values) == pytest.approx(sharpe(b.values))
    lo_a, hi_a = sb.sharpe_ci(a)
    lo_b, hi_b = sb.sharpe_ci(b)
    assert hi_b - lo_b > hi_a - lo_a


def test_zero_returns_sharpe_zero_ci_nan():
    z = pd.Series(np.zeros(300))
    assert sharpe(z.values) == 0.0
    lo, hi = sb.sharpe_ci(z)
    assert math.isnan(lo) and math.isnan(hi)


def test_sharpe_ci_short_series_nan():
    lo, hi = sb.sharpe_ci(pd.Series(np.random.default_rng(0).normal(size=19)))
    assert math.isnan(lo) and math.isnan(hi)


# -- time under water -----------------------------------------------------------


def test_time_under_water_longest_recovered_stretch():
    idx = pd.date_range("2024-01-01", periods=9, freq="D")
    eq = pd.Series([100, 110, 105, 100, 108, 111, 109, 112, 113], index=idx)
    tuw = sb.time_under_water(eq)
    assert tuw == {"bars": 3, "days": 4, "start": "2024-01-02", "end": "2024-01-06"}


def test_time_under_water_unrecovered_tail_counts():
    idx = pd.date_range("2024-01-01", periods=7, freq="D")
    eq = pd.Series([100, 105, 104, 106, 103, 102, 101], index=idx)
    tuw = sb.time_under_water(eq)
    assert tuw == {"bars": 3, "days": 3, "start": "2024-01-04", "end": "2024-01-07"}


def test_time_under_water_never_under():
    idx = pd.date_range("2024-01-01", periods=4, freq="D")
    tuw = sb.time_under_water(pd.Series([1.0, 2.0, 3.0, 4.0], index=idx))
    assert tuw == {"bars": 0, "days": 0, "start": None, "end": None}


# -- top trades -------------------------------------------------------------------


def _trade(r):
    t = datetime(2024, 1, 1)
    return Trade(t, t, 1, 100.0, 100.0 * (1 + r), r, 1)


def test_top_trades_share_on_a_hand_list():
    trades = [_trade(r) for r in (0.10, 0.20, -0.05, 0.01, 0.02)]
    out = sb.top_trades_share(trades, k=2)
    total = 1.10 * 1.20 * 0.95 * 1.01 * 1.02 - 1
    without = 0.95 * 1.01 * 1.02 - 1
    assert out["total"] == pytest.approx(total)
    assert out["without_top"] == pytest.approx(without)
    assert out["share_top"] == pytest.approx(1 - without / total)


def test_top_trades_share_losing_total_has_no_share():
    out = sb.top_trades_share([_trade(-0.1), _trade(0.02)], k=1)
    assert out["share_top"] is None
    assert sb.top_trades_share([])["share_top"] is None


# -- per year -----------------------------------------------------------------------


def test_per_year_compounds_each_calendar_year():
    idx = pd.to_datetime(["2020-06-01", "2020-12-31", "2021-01-04", "2021-07-01"])
    model = pd.Series([0.10, 0.10, -0.05, 0.02], index=idx)
    hold = pd.Series([0.01, 0.02, 0.03, -0.01], index=idx)
    rows = sb.per_year(model, hold)
    assert [r["year"] for r in rows] == [2020, 2021]
    assert rows[0]["model"] == pytest.approx(0.21)
    assert rows[0]["hold"] == pytest.approx(1.01 * 1.02 - 1)
    assert rows[1]["model"] == pytest.approx(0.95 * 1.02 - 1)
    assert rows[1]["hold"] == pytest.approx(1.03 * 0.99 - 1)


# -- turnover -------------------------------------------------------------------------


def test_turnover_counts_position_changes_per_year():
    pos = pd.Series([0, 1, 1, 0, 0, 1, 1, 1, 0, 0] * 25, dtype=float)
    assert sb.turnover(pos, periods=250) == pytest.approx(100.0)
    assert sb.turnover(pd.Series([], dtype=float)) == 0.0


# -- costs ----------------------------------------------------------------------------


@pytest.fixture
def timed():
    """Synthetic: a long/flat signal right 60% of the time about the bar it
    will actually earn on (next-bar fill), so it has a real edge that costs
    can erase."""
    rng = np.random.default_rng(1)
    n = 1500
    idx = pd.bdate_range("2019-01-01", periods=n)
    close = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, n)), index=idx)
    fut = np.roll(close.pct_change().fillna(0).to_numpy(), -2)
    hit = rng.random(n) < 0.60
    sig = pd.Series(np.where(hit, fut > 0, fut <= 0).astype(float), index=idx)
    return close.to_frame("close"), sig


BASE = BacktestConfig(allow_short=False)


def test_cost_stress_higher_cost_lower_sharpe(timed):
    hist, sig = timed
    rows = sb.cost_stress(hist, sig, base=BASE)
    assert [r["mult"] for r in rows] == [0, 1, 2, 3]
    assert [r["bps_side"] for r in rows] == pytest.approx([0, 10, 20, 30])
    s = [r["sharpe"] for r in rows]
    c = [r["cagr"] for r in rows]
    assert all(a > b for a, b in zip(s, s[1:]))
    assert all(a > b for a, b in zip(c, c[1:]))


def test_breakeven_sits_between_the_bracketing_multipliers(timed):
    hist, sig = timed
    rows = sb.cost_stress(hist, sig, base=BASE)
    i = next(i for i, r in enumerate(rows) if r["sharpe"] <= 0)
    assert i > 0
    be = sb.breakeven_bps(hist, sig, base=BASE)
    assert rows[i - 1]["bps_side"] < be < rows[i]["bps_side"]


def test_breakeven_none_when_no_edge_at_zero_cost(timed):
    hist, sig = timed
    assert sb.breakeven_bps(hist, 1.0 - sig, base=BASE) is None


def test_breakeven_capped(timed):
    hist, sig = timed
    assert sb.breakeven_bps(hist, sig, base=BASE, cap=1.0) == 1.0


# -- effective trials --------------------------------------------------------------------


def test_effective_trials_identical_series_is_one():
    r = pd.Series(np.random.default_rng(0).normal(size=500))
    n_eff, rho = sb.effective_trials([r] * 6)
    assert rho == pytest.approx(1.0)
    assert n_eff == pytest.approx(1.0)


def test_effective_trials_independent_noise_is_n():
    rng = np.random.default_rng(0)
    rs = [pd.Series(rng.normal(size=5000)) for _ in range(8)]
    n_eff, rho = sb.effective_trials(rs)
    assert rho < 0.05
    assert n_eff == pytest.approx(8, abs=0.5)


def test_effective_trials_single_series():
    n_eff, rho = sb.effective_trials([pd.Series([0.1, 0.2])])
    assert n_eff == 1 and math.isnan(rho)


# -- best of N permutation -------------------------------------------------------------------


@pytest.fixture
def noise_market():
    return pd.Series(np.random.default_rng(3).normal(0.0003, 0.011, 1500))


def _noise_models(n):
    return [pd.Series(np.random.default_rng(100 + i).integers(0, 2, 1500).astype(float))
            for i in range(n)]


def test_best_of_n_noise_models_not_significant(noise_market):
    pos = _noise_models(10)
    out = sb.best_of_n_permutation(pos, [noise_market] * 10, n_permutations=300)
    assert out["n_models"] == 10 and out["n_permutations"] == 300
    assert out["observed_best"] == pytest.approx(
        max(sharpe(p.values * noise_market.values) for p in pos))
    assert out["p_value"] > 0.05


def test_best_of_n_is_harder_to_pass_than_the_single_test_on_the_winner(noise_market):
    """The single-model test, run on the search's winner, does not know there
    was a search; the best-of-N null does."""
    pos = _noise_models(10)
    best = max(pos, key=lambda p: sharpe(p.values * noise_market.values))
    single = permutation_test(best, noise_market, n_permutations=300, seed=0).p_value
    out = sb.best_of_n_permutation(pos, [noise_market] * 10, n_permutations=300)
    assert out["p_value"] > single


def test_best_of_n_null_p_values_are_roughly_uniform():
    """Calibration: across many pure-noise searches the p-value should land
    below 0.05 about 5% of the time, not more."""
    ps = []
    for s in range(40):
        rng = np.random.default_rng(1000 + s)
        m = rng.normal(0.0003, 0.011, 1500)
        pos = [rng.integers(0, 2, 1500).astype(float) for _ in range(10)]
        ps.append(sb.best_of_n_permutation(pos, [m] * 10, n_permutations=50, seed=s)["p_value"])
    ps = np.array(ps)
    assert (ps < 0.05).mean() <= 0.15
    assert 0.3 < ps.mean() < 0.7


def test_best_of_n_planted_perfect_timing_is_significant(noise_market):
    pos = _noise_models(9) + [pd.Series((noise_market > 0).astype(float))]
    out = sb.best_of_n_permutation(pos, [noise_market] * 10, n_permutations=300)
    assert out["p_value"] < 0.05


# -- model source ------------------------------------------------------------------------------


MODEL = """# Donchian breakout
# Hypothesis: new 55-day highs keep going for a while
long_when(close > shift(highest(high, 55), 1))
exit_when(close < shift(lowest(low, 20), 1))
"""


def test_lint_flags_negative_shift_and_missing_hypothesis():
    warns = sb.lint("long_when(close > shift(close, -1))\nexit_when(close < sma(close, 5))\n")
    text = " ".join(warns).lower()
    assert "look-ahead" in text
    assert "hypothesis" in text
    assert any("shift(n=-1)" in w or "-1" in w for w in warns)


def test_lint_flags_negative_shift_keyword():
    assert any("look-ahead" in w for w in sb.lint("long_when(close > shift(close, n=-2))"))


@pytest.mark.parametrize("expr", ["change(close, -2)", "change(close, n=-1)", "momentum(close, -5)",
                                  "momentum(close, n=-5)", "shift(close, 0 - 1)", "shift(close, -(2))",
                                  "shift(close, k)"])
def test_lint_flags_every_negative_lag(expr):
    code = f"# hypothesis: x\nk = -3\nlong_when({expr} > 0)\nexit_when(close < 0)\n"
    warns = [w for w in sb.lint(code) if "look-ahead" in w]
    assert len(warns) == 1 and "line 3" in warns[0], warns


@pytest.mark.parametrize("expr", ["change(close, 5)", "change(close)", "momentum(close)",
                                  "momentum(close, 2 * 10)", "shift(close, k)", "shift(close, n)"])
def test_lint_leaves_backward_lags_alone(expr):
    code = f"# hypothesis: x\nk = 3\nlong_when({expr} > 0)\nexit_when(close < 0)\n"
    assert sb.lint(code) == []


def test_lint_flags_missing_entry_and_exit():
    warns = " ".join(sb.lint("# hypothesis: nothing\nx = sma(close, 10)\n"))
    assert "long_when" in warns and "exit_when" in warns


def test_lint_clean_model_has_no_warnings():
    assert sb.lint(MODEL) == []


def test_lint_reports_a_parse_error():
    assert sb.lint("long_when(close >")


def test_hypothesis_text():
    assert sb.hypothesis(MODEL) == "new 55-day highs keep going for a while"
    assert sb.hypothesis("long_when(close > 1)") is None


def test_param_count_on_a_sample_model():
    assert sb.param_count(MODEL) == 4
    code = "# 200 day trend, 20 day vol\ntrend = sma(close, 200)\nlong_when(close > trend)\n"
    assert sb.param_count(code) == 1


SETTINGS_MODEL = """# hypothesis: above a long average, held
# setting: trend = 200 range 100..300 step 25
# setting: volwin = 20 range 10..40 step 5
avg = sma(close, trend)
vol = stdev(change(close), volwin)
long_when(close > avg and vol < sma(vol, 250))
exit_when(close < avg)
"""


def test_param_count_counts_settings_and_remaining_literals():
    assert sb.param_count(SETTINGS_MODEL) == 3


def test_lint_quiet_on_two_used_settings():
    assert sb.lint(SETTINGS_MODEL) == []


def test_lint_warns_on_an_unused_setting():
    code = SETTINGS_MODEL.replace("# setting: volwin", "# setting: spare = 3 range 1..5 step 1\n# setting: volwin")
    warns = [w for w in sb.lint(code) if "spare" in w]
    assert len(warns) == 1 and "never used" in warns[0]


def test_lint_warns_when_more_than_two_settings():
    code = SETTINGS_MODEL.replace("250", "longwin").replace(
        "# setting: volwin", "# setting: longwin = 250 range 200..300 step 50\n# setting: volwin")
    warns = " ".join(sb.lint(code))
    assert "3 settings" in warns and "default" in warns


def test_lint_reports_a_malformed_setting():
    warns = sb.lint(SETTINGS_MODEL.replace("step 25", ""))
    assert any("line 2" in w and "setting" in w for w in warns)
    assert sb.param_count(SETTINGS_MODEL.replace("step 25", "")) == 1
