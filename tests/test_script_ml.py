"""Shun Script DSL sandbox + evaluation, and the numpy ML studio."""

import numpy as np
import pandas as pd
import pytest

from shunkan.analytics import indicators as ta
from shunkan.ml import train_model
from shunkan.script import ScriptError, run_script, settings


@pytest.fixture(scope="module")
def ohlc(provider_module):
    return provider_module.history("TEST", period="2y")


@pytest.fixture(scope="module")
def provider_module():
    from shunkan.data.provider import SyntheticProvider

    return SyntheticProvider()


# ------------------------------------------------------------- DSL: evaluation

def test_script_plots_match_direct_indicators(ohlc):
    r = run_script("fast = ema(close, 12)\nplot(fast, color='amber', title='F')", ohlc)
    assert len(r.plots) == 1
    p = r.plots[0]
    assert p["title"] == "F" and p["color"] == "#f0a826"
    close = ohlc[[c for c in ohlc.columns if c.lower() == "close"][0]].astype(float)
    pd.testing.assert_series_equal(p["values"], ta.ema(close, 12), check_names=False)


def test_script_signal_and_arithmetic(ohlc):
    src = """
fast = ema(close, 10)
slow = ema(close, 40)
spread = (fast - slow) / slow
long_when(cross_above(fast, slow))
short_when(cross_below(fast, slow))
exit_when(abs(spread) < 0.001)
"""
    r = run_script(src, ohlc)
    assert r.signal is not None
    assert set(np.unique(r.signal)) <= {-1.0, 0.0, 1.0}
    assert (r.signal != 0).any()
    assert "spread" in r.variables


def test_script_bool_logic_and_compare(ohlc):
    r = run_script("hot = rsi(close, 14) > 70\ncold = rsi(close, 14) < 30\n"
                   "long_when(cold)\nshort_when(hot and volume > 0)", ohlc)
    assert r.signal is not None


def test_script_error_carries_line_number(ohlc):
    with pytest.raises(ScriptError, match="line 2"):
        run_script("x = ema(close, 5)\ny = nope(x)", ohlc)


# ------------------------------------------------------------- DSL: sandbox

@pytest.mark.parametrize("evil", [
    "import os",
    "__import__('os')",
    "open('/etc/passwd')",
    "close.__class__",
    "(lambda: 1)()",
    "for i in close: pass",
    "x = [1,2,3]",
    "exec('1')",
    "close[0]",
    "while True: pass",
])
def test_script_sandbox_rejects(evil, ohlc):
    with pytest.raises(ScriptError):
        run_script(evil, ohlc)


def test_script_cannot_shadow_builtins(ohlc):
    with pytest.raises(ScriptError, match="reassign"):
        run_script("close = 1", ohlc)


# ------------------------------------------------------------- DSL: settings

SET_MODEL = """# hypothesis: x
# setting: trend = 200 range 100..300 step 25
#setting:  k = 1.5 range 0.5..2.5 step 0.5
avg = sma(close, trend)
long_when(close > avg * k / 1.5)
exit_when(close < avg)
"""


def test_settings_parse_ints_floats_and_values():
    s = settings(SET_MODEL)
    assert [x["name"] for x in s] == ["trend", "k"]
    t, k = s
    assert t["default"] == 200 and isinstance(t["default"], int)
    assert t["lo"] == 100 and t["hi"] == 300 and t["step"] == 25
    assert t["values"] == list(range(100, 301, 25))
    assert all(isinstance(v, int) for v in t["values"])
    assert t["line"] == 2
    assert isinstance(k["default"], float) and k["values"] == [0.5, 1.0, 1.5, 2.0, 2.5]


def test_settings_include_an_off_grid_default():
    s = settings("# setting: entry = 55 range 20..100 step 10\n")[0]
    assert s["values"] == [20, 30, 40, 50, 55, 60, 70, 80, 90, 100]


def test_settings_none_declared():
    assert settings("long_when(close > 1)") == []


@pytest.mark.parametrize("line,why", [
    ("# setting: trend 200 range 100..300 step 25", "malformed"),
    ("# setting: trend = 200 range 100..300", "malformed"),
    ("# setting: trend = 400 range 100..300 step 25", "outside"),
    ("# setting: trend = 200 range 300..100 step 25", "range"),
    ("# setting: trend = 200 range 100..300 step 0", "step"),
    ("# setting: sma = 200 range 100..300 step 25", "shadows"),
    ("# setting: close = 200 range 100..300 step 25", "shadows"),
    ("# setting: if = 2 range 1..3 step 1", "identifier"),
    ("# setting: trend = 2 range 1..3 step 1\n# setting: trend = 2 range 1..3 step 1", "twice"),
    ("# setting: n = 1 range 1..100000 step 1", "values"),
])
def test_settings_malformed_lines_raise(line, why):
    with pytest.raises(ScriptError, match=why) as e:
        settings(line)
    assert e.value.line is not None


def test_run_script_injects_defaults_and_overrides(ohlc):
    base = run_script(SET_MODEL, ohlc)
    lit = run_script(SET_MODEL.replace("sma(close, trend)", "sma(close, 200)"), ohlc)
    pd.testing.assert_series_equal(base.signal, lit.signal)
    over = run_script(SET_MODEL, ohlc, settings={"trend": 100})
    lit100 = run_script(SET_MODEL.replace("sma(close, trend)", "sma(close, 100)"), ohlc)
    pd.testing.assert_series_equal(over.signal, lit100.signal)
    assert not over.signal.equals(base.signal)


def test_run_script_settings_are_read_only(ohlc):
    with pytest.raises(ScriptError, match="setting"):
        run_script(SET_MODEL + "trend = 5\n", ohlc)


def test_run_script_rejects_unknown_or_fractional_overrides(ohlc):
    with pytest.raises(ScriptError, match="unknown setting"):
        run_script(SET_MODEL, ohlc, settings={"nope": 1})
    with pytest.raises(ScriptError, match="whole number"):
        run_script(SET_MODEL, ohlc, settings={"trend": 150.5})
    r = run_script(SET_MODEL, ohlc, settings={"trend": 150.0, "k": 1})
    assert r.signal is not None


def test_builtin_names_match_the_environment(ohlc):
    from shunkan.script.engine import BUILTIN_NAMES, _build_env, ScriptResult

    env, funcs, _ = _build_env(ohlc, ScriptResult())
    assert BUILTIN_NAMES == frozenset(env) | frozenset(funcs)


# ------------------------------------------------------------- ML studio

FEATS = ["ret1", "ret5", "rsi14", "ema_gap", "vol20"]


@pytest.fixture(scope="module")
def trained(ohlc):
    return train_model(ohlc, FEATS, model="stumps", horizon=5)


def test_ml_split_is_chronological_and_sized(trained):
    assert trained.n_train > trained.n_test > 40
    assert len(trained.test_index) == len(trained.equity_model)


def test_ml_metrics_in_range(trained):
    for v in (trained.acc_train, trained.acc_test, trained.baseline_test):
        assert 0.0 <= v <= 1.0
    assert abs(sum(trained.importances.values()) - 1.0) < 1e-9


def test_ml_ridge_also_runs(ohlc):
    r = train_model(ohlc, FEATS, model="ridge", horizon=5)
    assert r.model == "ridge" and 0.0 <= r.acc_test <= 1.0


def test_ml_deterministic(ohlc):
    a = train_model(ohlc, FEATS, model="stumps")
    b = train_model(ohlc, FEATS, model="stumps")
    assert a.acc_test == b.acc_test
    np.testing.assert_array_equal(a.equity_model, b.equity_model)


def test_ml_refuses_thin_data(ohlc):
    with pytest.raises(ValueError, match="not enough to say anything honest"):
        train_model(ohlc.head(100), FEATS)


def test_ml_refuses_unknown_model(ohlc):
    with pytest.raises(ValueError, match="ridge' or 'stumps"):
        train_model(ohlc, FEATS, model="lstm")


def test_ml_split_purges_labels_that_reach_the_test_window(ohlc):
    from shunkan.ml.engine import _matrix

    for h in (1, 5, 20):
        r = train_model(ohlc, ["ret5", "rsi14", "ema_gap"], model="ridge", horizon=h)
        rows = len(_matrix(ohlc, r.features, h)[0])
        assert r.purged == h and r.embargo >= 1
        assert r.n_train + r.purged + r.embargo + r.n_test == rows
        # the last train label ends before the first test row's price
        assert r.n_train - 1 + h < rows - r.n_test


def test_ml_refuses_zero_horizon(ohlc):
    with pytest.raises(ValueError):
        train_model(ohlc, ["ret5", "rsi14"], horizon=0)


def test_function_names_match_the_built_ins():
    from shunkan.script.engine import FUNCTION_NAMES, ScriptResult, _build_env

    idx = pd.bdate_range("2024-01-01", periods=5)
    ohlc = pd.DataFrame({c: 1.0 for c in ("open", "high", "low", "close")}, index=idx)
    _, funcs, _ = _build_env(ohlc, ScriptResult())
    assert set(FUNCTION_NAMES) == set(funcs)
