import json
import tomllib
from datetime import date, timedelta
from importlib import resources
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from shunkan.backtest import robustness as rb
from shunkan.backtest import scoreboard as sb
from shunkan.backtest.trials import TrialLedger
from shunkan.data.provider import SyntheticProvider
from shunkan.lab import Lab
from shunkan.store import HistoryArchive

ROOT = Path(__file__).resolve().parents[1]

MODEL = """# hypothesis: closes above the 50-day average keep rising
long_when(close > sma(close, 50))
exit_when(close < sma(close, 50))
"""


def _lab(tmp_path, provider=None, ledger=None):
    return Lab(tmp_path / "lab", provider or SyntheticProvider(),
               ledger or TrialLedger(tmp_path / "trials.json"),
               HistoryArchive(tmp_path / "store"))


def _bars(end: date, n: int, seed: int = 1, market: str = "NSE") -> pd.DataFrame:
    """n sessions of `market` ending at `end` (business days where its calendar has none)."""
    from shunkan.markets import rules

    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end=pd.Timestamp(end), periods=int(n * 1.1) + 30)
    idx = pd.DatetimeIndex([d for d in days if not rules.closed(market, d)])[-n:]
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n)))
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99,
                         "close": close, "volume": 1000}, index=idx)


class Feed:
    history_source = "test-feed"

    def __init__(self, frame):
        self.frame, self.calls = frame, []

    def history(self, symbol, period="1y", interval="1d"):
        self.calls.append((symbol, period))
        return self.frame


class NoFeed:
    def history(self, *a, **k):
        raise AssertionError("provider called although the store was fresh")


def test_models_seed_from_examples(tmp_path):
    lab = _lab(tmp_path)
    ms = lab.models()
    assert [m["name"] for m in ms] == ["01_trend_calm", "02_donchian", "03_rsi2_pullback",
                                       "04_tsmom_12m", "05_golden_cross", "06_three_down"]
    assert len(list((tmp_path / "lab" / "models").glob("*.shn"))) == 6
    trend = next(m for m in ms if m["name"] == "01_trend_calm")
    assert [(d["name"], len(d["values"])) for d in trend["settings"]] == [("trend", 9), ("volwin", 7)]
    assert next(m for m in ms if m["name"] == "06_three_down")["settings"] == []
    for m in ms:
        assert m["hypothesis"] and "after the first real-data run" in m["code"].splitlines()[1]
        assert isinstance(m["params"], int) and isinstance(m["lint"], list)
    assert next(m for m in ms if m["name"] == "01_trend_calm")["params"] == 4
    for p in (tmp_path / "lab" / "models").glob("*.shn"):
        p.unlink()
    assert len(lab.models()) == 6


def test_examples_ship_as_package_data():
    names = sorted(p.name for p in resources.files("shunkan.lab").joinpath("examples").iterdir()
                   if p.name.endswith(".shn"))
    assert len(names) == 6
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "examples/*.shn" in cfg["tool"]["setuptools"]["package-data"]["shunkan.lab"]


@pytest.mark.parametrize("name", ["", "A", "../evil", "a/b", "a.shn", "x" * 41, "..", "a b",
                                  "/tmp/x", "a\\b", "con", "nul", "com1", "lpt9"])
def test_save_rejects_bad_names(tmp_path, name):
    lab = _lab(tmp_path)
    with pytest.raises(ValueError):
        lab.save(name, MODEL)
    assert not (tmp_path / "evil.shn").exists() and not (tmp_path / "lab" / "evil.shn").exists()


def test_save_writes_inside_models(tmp_path):
    lab = _lab(tmp_path)
    m = lab.save("my_model", MODEL)
    assert m["name"] == "my_model" and m["hypothesis"].startswith("closes above")
    assert (tmp_path / "lab" / "models" / "my_model.shn").read_text() == MODEL
    assert "my_model" in [x["name"] for x in lab.models()]


def test_run_refuses_without_hypothesis(tmp_path):
    lab = _lab(tmp_path)
    lab.save("bare", "long_when(close > sma(close, 50))\nexit_when(close < sma(close, 50))\n")
    with pytest.raises(ValueError, match="hypothesis"):
        lab.run("bare")
    assert lab.ledger.count("NIFTY") == 0
    assert not (tmp_path / "lab" / "runs.jsonl").exists()


def test_run_unknown_model(tmp_path):
    with pytest.raises(ValueError, match="no model"):
        _lab(tmp_path).run("nope")


def test_run_writes_ledger_runs_and_returns(tmp_path):
    lab = _lab(tmp_path)
    lab.save("m", MODEL)
    runs = lab.run("m")
    assert [r["symbol"] for r in runs] == ["NIFTY", "BANKNIFTY"]
    assert lab.ledger.count("NIFTY") == 1 and lab.ledger.count("BANKNIFTY") == 1
    lines = (tmp_path / "lab" / "runs.jsonl").read_text().splitlines()
    assert len(lines) == 2
    for r, line in zip(runs, lines):
        saved = json.loads(line)
        assert saved["id"] == r["id"] and saved["model"] == "m" and "equity" not in saved
        ret = pd.read_parquet(tmp_path / "lab" / "returns" / f"{r['id']}.parquet")
        assert list(ret.columns) == ["ret", "pos", "bar"]
        assert ret.index.min() >= pd.Timestamp("2020-01-01")
        assert r["data"]["synthetic"] is True and "synthetic" in r["data"]["note"]
        json.dumps(r, allow_nan=False)
        for k in ("dsr", "test_sharpe", "build_sharpe", "hold_sharpe", "p_timing", "passes",
                  "sharpe_ci", "time_under_water", "top_trades", "per_year", "turnover",
                  "exposure", "cost_stress", "breakeven_bps", "equity", "hold_equity",
                  "in_market_now", "trials", "verdict"):
            assert k in r, k
        assert [c["mult"] for c in r["cost_stress"]] == [0, 1, 2, 3]
        assert all(y["year"] >= 2020 for y in r["per_year"])
        assert r["trials"]["n"] == 1
    assert not (tmp_path / "store" / "history").exists()


def test_run_is_long_flat(tmp_path):
    lab = _lab(tmp_path)
    lab.save("short", "# hypothesis: shorting works\nshort_when(close > 0)\n")
    r = lab.run("short", symbols=("NIFTY",))[0]
    ret = pd.read_parquet(tmp_path / "lab" / "returns" / f"{r['id']}.parquet")
    assert (ret["pos"] == 0).all() and r["exposure"] == 0


def test_rerun_same_code_adds_run_not_trial(tmp_path):
    lab = _lab(tmp_path)
    lab.save("m", MODEL)
    lab.run("m", symbols=("NIFTY",))
    lab.run("m", symbols=("NIFTY",))
    assert lab.ledger.count("NIFTY") == 1
    assert len((tmp_path / "lab" / "runs.jsonl").read_text().splitlines()) == 2
    lab.save("m", MODEL.replace("50", "60"))
    lab.run("m", symbols=("NIFTY",))
    assert lab.ledger.count("NIFTY") == 2


def _planted(lab, model, sharpe, n, seed):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(n)
    x = (x - x.mean()) / x.std(ddof=1)
    ret = 0.01 * x + sharpe / np.sqrt(252) * 0.01
    idx = pd.bdate_range("2021-01-01", periods=n)
    frame = pd.DataFrame({"ret": ret, "pos": 1.0, "bar": ret}, index=idx)
    lab.ledger.record("NIFTY", {"model": model}, sharpe)
    rid = f"{model}-run"
    lab._store({"id": rid, "ts": "2026-11-25T00:00:00+00:00", "model": model,
                "symbol": "NIFTY", "params": 2, "test_sharpe": sharpe, "build_sharpe": 0.5,
                "hold_sharpe": 0.7, "p_timing": 0.01, "timing_significant": True,
                "dsr": 0.5}, frame, {"equity": [], "hold_equity": []})


def test_board_ranks_by_dsr_not_sharpe(tmp_path):
    lab = _lab(tmp_path)
    _planted(lab, "short_hot", 3.0, 100, 1)
    _planted(lab, "long_calm", 1.5, 2500, 2)
    b = lab.board()
    rows = [r for r in b["rows"] if r["symbol"] == "NIFTY"]
    assert [r["model"] for r in rows] == ["long_calm", "short_hot"]
    assert rows[0]["test_sharpe"] < rows[1]["test_sharpe"]
    assert rows[0]["dsr"] > rows[1]["dsr"]
    assert rows[0]["dsr_at_run"] == 0.5
    sym = b["symbols"]["NIFTY"]
    assert sym["trials"]["n"] == 2
    assert sym["measured_spread"] == pytest.approx(np.std([3.0, 1.5], ddof=1))
    assert sym["spread_used"] == pytest.approx(1.06066, abs=1e-4)


def test_board_breaks_a_dsr_tie_by_test_sharpe():
    from shunkan.lab.lab import board_order

    rows = [{"model": "a", "dsr": 0.001, "test_sharpe": 0.2}, {"model": "b", "dsr": None, "test_sharpe": 2.0},
            {"model": "c", "dsr": 0.0, "test_sharpe": 0.9}, {"model": "d", "dsr": 0.0, "test_sharpe": None},
            {"model": "e", "dsr": 0.97, "test_sharpe": 0.1}, {"model": "f", "dsr": 1e-11, "test_sharpe": -0.3},
            {"model": "g", "dsr": None, "test_sharpe": None}]
    assert [r["model"] for r in board_order(rows)] == ["e", "c", "a", "f", "d", "b", "g"]


def test_board_puts_a_pass_above_a_fail_that_rounds_the_same():
    from shunkan.lab.lab import board_order

    rows = [{"model": "fail", "dsr": 0.946, "test_sharpe": 1.4},
            {"model": "pass", "dsr": 0.954, "test_sharpe": 0.9},
            {"model": "at", "dsr": 0.95, "test_sharpe": 2.0},
            {"model": "low", "dsr": 0.94, "test_sharpe": 3.0}]
    assert [r["model"] for r in board_order(rows)] == ["pass", "at", "fail", "low"]


def test_board_after_real_runs(tmp_path):
    lab = _lab(tmp_path)
    for name in ("01_trend_calm", "02_donchian", "04_tsmom_12m"):
        lab.run(name)
    lab.run("02_donchian")
    lean = lab.board()
    assert all("equity" not in r and "hold_equity" not in r for r in lean["rows"])
    b = lab.board(curves=True)
    assert [r["id"] for r in b["rows"]] == [r["id"] for r in lean["rows"]]
    json.dumps(b, allow_nan=False)
    assert len(b["rows"]) == 6
    dsrs = [r["dsr"] for r in b["rows"]]
    finite = [round(d, 2) for d in dsrs if d is not None]
    assert finite == sorted(finite, reverse=True) and dsrs.count(None) == len(dsrs) - len(finite)
    from shunkan.lab.lab import board_order
    assert [r["id"] for r in board_order(b["rows"])] == [r["id"] for r in b["rows"]]
    for r in b["rows"]:
        for k in ("dsr", "test_sharpe", "build_sharpe", "hold_sharpe", "p_timing", "passes",
                  "equity", "hold_equity"):
            assert k in r
        assert r["passes"] == bool(r["timing_significant"] and r["dsr"] is not None
                                   and r["dsr"] > 0.95)
        assert r["trials"]["n"] == 3 and "3 configurations" in r["verdict"]
    for sym in ("NIFTY", "BANKNIFTY"):
        s = b["symbols"][sym]
        assert s["trials"]["n"] == 3 and "3 configurations" in s["trials"]["source"]
        assert s["n_eff"] is not None and 1 <= s["n_eff"] <= 3
        assert s["best_of_n"]["n_models"] == 3 and s["best_of_n"]["n_permutations"] == 500
    g = b["gauges"]
    assert g["backtests"]["value"] == 8 and g["backtests"]["band"] == "green"
    assert g["backtests"]["bands"] == [30, 70] and g["backtests"]["label"] == "likely fine"
    assert g["models"]["01_trend_calm"]["params"]["value"] == 4
    assert g["models"]["02_donchian"]["hours"]["value"] >= 0


def test_board_deflates_by_todays_trial_count(tmp_path):
    lab = _lab(tmp_path)
    first = lab.run("01_trend_calm", symbols=("NIFTY",))[0]
    assert first["trials"]["n"] == 1
    for name in ("02_donchian", "03_rsi2_pullback", "04_tsmom_12m", "05_golden_cross"):
        lab.run(name, symbols=("NIFTY",))
    row = next(r for r in lab.board()["rows"] if r["model"] == "01_trend_calm")
    assert row["dsr_at_run"] == first["dsr"] and row["trials_at_run"]["n"] == 1
    assert row["trials"]["n"] == 5 and row["dsr"] < first["dsr"]
    assert row["expected_max_sharpe"] > 0 == first["expected_max_sharpe"]
    assert "5 configurations" in row["verdict"]


def test_gauge_bands():
    from shunkan.lab.lab import _gauge

    assert _gauge(30, 30, 70)["band"] == "green"
    assert _gauge(31, 30, 70)["band"] == "amber"
    assert _gauge(70, 30, 70)["label"] == "possibly overfit"
    assert _gauge(71, 30, 70) == {"value": 71, "bands": [30, 70], "band": "red",
                                  "label": "probably overfit"}


def test_hours_span_first_to_last_run(tmp_path, monkeypatch):
    lab = _lab(tmp_path)
    lab.save("m", MODEL)
    t0 = pd.Timestamp("2026-11-25T08:00:00Z")
    monkeypatch.setattr(lab, "_now", lambda: t0)
    lab.run("m", symbols=("NIFTY",))
    monkeypatch.setattr(lab, "_now", lambda: t0 + pd.Timedelta(hours=17.5))
    lab.run("m", symbols=("NIFTY",))
    h = lab.board()["gauges"]["models"]["m"]["hours"]
    assert h["value"] == pytest.approx(17.5) and h["band"] == "red"


def test_store_first_when_fresh(tmp_path):
    lab = _lab(tmp_path, provider=NoFeed())
    lab.archive.upsert("^NSEI", _bars(date.today() - timedelta(days=1), 300), "yahoo/nse", full=True)
    df, note = lab.history("NIFTY")
    assert len(df) == 300 and list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert isinstance(df.index, pd.DatetimeIndex)
    assert "store" in note and "yahoo/nse" in note
    assert (tmp_path / "store" / "history" / "_NSEI.parquet").exists()


def test_stale_store_fetches_and_upserts(tmp_path):
    feed = Feed(_bars(date.today(), 50, seed=2))
    lab = _lab(tmp_path, provider=feed)
    lab.archive.upsert("^NSEBANK", _bars(date.today() - timedelta(days=30), 300), "yahoo/nse")
    df, note = lab.history("BANKNIFTY")
    assert feed.calls == [("NSE:BANKNIFTY", "max")]
    stored = lab.archive.read("^NSEBANK")
    assert pd.to_datetime(stored["date"]).max().date() >= date.today() - timedelta(days=4)
    assert stored["source"].iloc[-1] == "test-feed"
    assert len(df) == len(stored) > 300 and "test-feed" in note


def test_missing_store_fetches(tmp_path):
    feed = Feed(_bars(date.today(), 50))
    lab = _lab(tmp_path, provider=feed)
    lab.history("NIFTY")
    assert feed.calls and lab.archive.read("^NSEI") is not None


def test_unknown_source_is_named(tmp_path):
    feed = Feed(_bars(date.today(), 50))
    del Feed.history_source
    try:
        lab = _lab(tmp_path, provider=feed)
        _, note = lab.history("NIFTY")
        assert lab.archive.read("^NSEI")["source"].iloc[-1] == "unknown"
    finally:
        Feed.history_source = "test-feed"


def test_offline_never_overwrites_a_stale_store(tmp_path):
    lab = _lab(tmp_path)
    old = _bars(date.today() - timedelta(days=30), 300)
    lab.archive.upsert("^NSEI", old, "yahoo/nse")
    df, note = lab.history("NIFTY")
    assert len(df) == 300 and "stale" in note
    assert lab.archive.read("^NSEI")["source"].eq("yahoo/nse").all()


def test_bad_symbol(tmp_path):
    with pytest.raises(ValueError):
        _lab(tmp_path).history("../x")


def test_curves_for_one_run(tmp_path):
    from shunkan.lab.lab import UnknownRun

    lab = _lab(tmp_path)
    lab.save("m", MODEL)
    run = lab.run("m", symbols=("NIFTY",))[0]
    c = lab.curves(run["id"])
    assert c["id"] == run["id"] and c["symbol"] == "NIFTY" and c["model"] == "m"
    assert c["equity"] == run["equity"] and c["hold_equity"] == run["hold_equity"]
    assert c["equity"][0][1] == 1.0 and c["data"]["synthetic"] is True
    assert c["equity"][-1][0] == run["data"]["last"] == c["hold_equity"][-1][0]
    dates = [d for d, _ in c["equity"]]
    assert dates == sorted(set(dates))
    for bad in ("../runs", "20261125T121354-zzzzzzzz", "20991231T000000-0000abcd", None):
        with pytest.raises(UnknownRun):
            lab.curves(bad)


def test_index_spellings_are_one_symbol(tmp_path):
    lab = _lab(tmp_path)
    lab.save("m", MODEL)
    a = lab.run("m", symbols=("NIFTY",))[0]
    b = lab.run("m", symbols=("^NSEI",))[0]
    c = lab.run("m", symbols=("^nsebank",))[0]
    assert (a["symbol"], b["symbol"], c["symbol"]) == ("NIFTY", "NIFTY", "BANKNIFTY")
    assert lab.ledger.count("NIFTY") == 1 and lab.ledger.count("^NSEI") == 1
    assert b["trials"]["n"] == 1
    board = lab.board()
    assert sorted((r["model"], r["symbol"]) for r in board["rows"]) == [("m", "BANKNIFTY"), ("m", "NIFTY")]
    assert set(board["symbols"]) == {"NIFTY", "BANKNIFTY"}


def test_old_runs_under_an_alias_join_the_board(tmp_path):
    lab = _lab(tmp_path)
    _planted(lab, "old", 1.5, 300, 3)
    lines = (tmp_path / "lab" / "runs.jsonl").read_text().replace('"symbol":"NIFTY"', '"symbol":"^NSEI"')
    (tmp_path / "lab" / "runs.jsonl").write_text(lines)
    lab.save("m", MODEL)
    lab.run("m", symbols=("NIFTY",))
    b = lab.board()
    assert {r["symbol"] for r in b["rows"]} == {"NIFTY"} and len(b["rows"]) == 2
    assert set(b["symbols"]) == {"NIFTY"} and b["symbols"]["NIFTY"]["models"] == 2


def test_board_never_counts_fewer_trials_than_the_runs_file(tmp_path):
    lab = _lab(tmp_path)
    for name in ("01_trend_calm", "02_donchian", "04_tsmom_12m"):
        lab.run(name, symbols=("NIFTY",))
    lab.run("02_donchian", symbols=("NIFTY",))
    full = lab.board()
    assert full["symbols"]["NIFTY"]["trials"]["set_by"] == "ledger"
    fresh = Lab(lab.root, lab.provider, TrialLedger(), lab.archive)
    b = fresh.board()
    t = b["symbols"]["NIFTY"]["trials"]
    assert t["n"] == 3 and t["ledger_n"] == 1 and t["runs_n"] == 3 and t["set_by"] == "runs"
    assert "runs file" in t["source"]
    before = {r["model"]: r for r in full["rows"]}
    for r in b["rows"]:
        assert r["trials"]["n"] == 3 and r["dsr"] == pytest.approx(before[r["model"]]["dsr"], abs=0.05)
    run = fresh.run("05_golden_cross", symbols=("NIFTY",))[0]
    assert run["trials"]["n"] == 4 and run["trials"]["set_by"] == "runs"


def test_models_and_runs_carry_the_code_hash(tmp_path):
    import hashlib

    lab = _lab(tmp_path)
    for m in lab.models():
        assert m["code_sha256"] == hashlib.sha256(m["code"].encode()).hexdigest()
    saved = lab.save("m", MODEL)
    assert saved["code_sha256"] == hashlib.sha256(MODEL.encode()).hexdigest()
    run = lab.run("m", symbols=("NIFTY",))[0]
    assert run["code_sha256"] == saved["code_sha256"]
    edited = lab.save("m", MODEL.replace("50", "60"))
    assert edited["code_sha256"] != run["code_sha256"]


OLD_EXAMPLES = {
    "01_trend_calm": "trend = sma(close, 200)\nvol = stdev(change(close), 20)\ncalm = vol < sma(vol, 250)\n"
                     "long_when(close > trend and calm)\nexit_when(close < trend or vol > sma(vol, 250))\n",
    "02_donchian": "long_when(close > shift(highest(high, 55), 1))\n"
                   "exit_when(close < shift(lowest(low, 20), 1))\n",
    "03_rsi2_pullback": "up = close > sma(close, 200)\nlong_when(rsi(close, 2) < 10 and up)\n"
                        "exit_when(close > sma(close, 5))\n",
    "04_tsmom_12m": "long_when(change(close, 252) > 0)\nexit_when(change(close, 252) < 0)\n",
    "05_golden_cross": "long_when(cross_above(sma(close, 50), sma(close, 200)))\n"
                       "exit_when(cross_below(sma(close, 50), sma(close, 200)))\n",
    "06_three_down": "d = change(close, 1)\nlong_when(d < 0 and shift(d, 1) < 0 and shift(d, 2) < 0)\n"
                     "exit_when(d > 0)\n",
}


def _example(name):
    return resources.files("shunkan.lab").joinpath("examples", f"{name}.shn").read_text()


@pytest.mark.parametrize("name", sorted(OLD_EXAMPLES))
def test_examples_keep_their_signals_at_default_settings(name):
    from shunkan.backtest.engine import run_backtest
    from shunkan.lab.lab import CFG
    from shunkan.script import run_script, settings

    code = _example(name)
    px = _bars(date(2026, 11, 20), 1800, seed=4)
    old, new = run_script(OLD_EXAMPLES[name], px).signal, run_script(code, px).signal
    pd.testing.assert_series_equal(old, new)
    a, b = run_backtest(px, old, CFG), run_backtest(px, new, CFG)
    pd.testing.assert_series_equal(a.positions, b.positions)
    assert (a.positions > 0).any()
    declared = settings(code)
    if name == "06_three_down":
        assert declared == [] and "settings added" not in code
    else:
        assert len(declared) == 2 and "# settings added 25-Nov-2026" in code
        assert not [w for w in sb.lint(code) if "setting" in w]
        assert sb.param_count(code) <= sb.param_count(OLD_EXAMPLES[name])


def test_an_existing_install_keeps_its_model_files(tmp_path):
    lab = _lab(tmp_path)
    d = tmp_path / "lab" / "models"
    d.mkdir(parents=True)
    mine = "# hypothesis: old\n" + OLD_EXAMPLES["01_trend_calm"]
    (d / "01_trend_calm.shn").write_text(mine)
    assert [m["name"] for m in lab.models()] == ["01_trend_calm"]
    lab.save("other", MODEL)
    assert (d / "01_trend_calm.shn").read_text() == mine


def _fp(cfg):
    from shunkan.backtest.trials import fingerprint
    return fingerprint(cfg)


@pytest.fixture(scope="module")
def robust(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("robust")
    lab = _lab(tmp)
    lab.models()
    before = {s: lab.ledger.count(s) for s in ("NIFTY", "BANKNIFTY")}
    return lab, lab.robustness("01_trend_calm", "NIFTY"), before


def test_robustness_shape_and_saved(robust):
    lab, r, _ = robust
    json.dumps(r, allow_nan=False)
    assert r["kind"] == "robustness" and r["model"] == "01_trend_calm" and r["symbol"] == "NIFTY"
    assert r["x"] == "trend" and r["y"] == "volwin" and r["held"] == {} and r["map_note"] is None
    assert [s["name"] for s in r["settings"]] == ["trend", "volwin"]
    g = r["grid"]
    assert g["xs"] == list(range(100, 301, 25)) and g["ys"] == list(range(10, 41, 5))
    assert g["cells"] == 63 and len(g["build_sharpe"]) == 9 and len(g["test_sharpe"][0]) == 7
    assert "returns_build" not in g and "trials" not in g
    assert g["default"]["settings"] == {"trend": 200, "volwin": 20}
    assert set(r["plateau"]) == {"peak", "default"}
    assert r["pbo"]["n_configs"] == 63 and r["pbo"]["pbo"] is not None
    wf = r["walk_forward"]
    assert [(c["is_years"], c["oos_months"]) for c in wf["rolling"]["cluster"]] == [
        (2, 6), (2, 12), (3, 6), (3, 12), (4, 6), (4, 12)]
    assert [(c["is_years"], c["oos_months"]) for c in wf["anchored"]["cluster"]] == [(3, 12)]
    d = wf["rolling"]["default"]
    assert d["is_years"] == 3 and d["windows"] and d["equity"][0][1] == 1.0
    assert "trials" not in wf["rolling"]
    assert r["trade_mc"]["n_trades"] > 0 and r["random_entry"]["n"] == 1000
    assert r["jitter"]["n"] == 50 and "trials" not in r["jitter"]
    assert r["jitter"]["distinct"] == len(r["jitter"]["draws"]) >= 10
    run, cross = r["run"], r["cross"]
    assert run["test_sharpe"] is not None and run["id"] and run["symbol"] == "NIFTY"
    assert cross["symbol"] == "BANKNIFTY" and cross["test_sharpe"] is not None
    steps = [f["step"] for f in r["funnel"]]
    assert len(steps) == 10 and steps[0] == "written hypothesis"
    assert steps[-1] == "positive test Sharpe on the cross-check (BANKNIFTY)"
    cx = r["funnel"][-1]
    assert cx["passed"] == (cross["test_sharpe"] > 0)
    assert ("gate there PASS" if cross["passes"] else "gate there FAIL") in cx["detail"]
    assert "BANKNIFTY" in cx["detail"]
    pb = next(f for f in r["funnel"] if f["step"] == "PBO < 0.3")
    assert pb["passed"] == (r["pbo"]["pbo"] < 0.3)
    band = rb.pbo_band(r["pbo"]["pbo"])
    assert r["pbo"]["verdict"].startswith(band)
    assert pb["passed"] == (band == "unlikely to be overfit")
    d = r["walk_forward"]["rolling"]["default"]
    assert [p[0] for p in d["hold_equity"]] == [p[0] for p in d["equity"]]
    assert all(p[1] > 0 for p in d["hold_equity"])
    mc = r["trade_mc"]
    assert len(mc["actual_equity"]) == mc["n_trades"] + 1 and mc["actual_equity"][0] == 1.0
    alive = [f["survives"] for f in r["funnel"]]
    assert alive == sorted(alive, reverse=True)
    assert r["survived"] == sum(alive) and r["verdict"]
    assert all(isinstance(f["detail"], str) and f["detail"] for f in r["funnel"])
    saved = json.loads((lab.root / "robust" / f"{r['id']}.json").read_text())
    at_run = ("run", "cross", "funnel", "survived", "verdict")

    def stored(x):
        return {**{k: v for k, v in x.items() if k != "instrument"}, "symbol": x["instrument"]}

    exp = {**{k: v for k, v in r.items() if not k.endswith("_at_run")},
           **{k: r[f"{k}_at_run"] for k in at_run}, "pbo": saved["pbo"]}
    exp = {**stored(exp), "run": stored(exp["run"]), "cross": stored(exp["cross"]),
           "trials_added": {"NSE:NIFTY": r["trials_added"]["NIFTY"],
                            "NSE:BANKNIFTY": r["trials_added"]["BANKNIFTY"]}}
    assert saved == exp and saved["symbol"] == r["instrument"] == "NSE:NIFTY"
    assert saved["pbo"]["verdict"] == r["pbo"]["verdict"]
    assert r["run"]["dsr"] == pytest.approx(r["run_at_run"]["dsr"])
    assert [f["status"] for f in r["funnel"]] == [f["status"] for f in r["funnel_at_run"]]
    assert lab.robustness_latest("01_trend_calm", "^NSEI") == r
    lines = [json.loads(x) for x in lab.runs_path.read_text().splitlines()]
    rob = [x for x in lines if x.get("kind") == "robustness"]
    assert len(rob) == 1 and rob[0]["id"] == r["id"] and len(json.dumps(rob[0])) < 8000
    assert all(x.get("kind") != "robustness" for x in lab.board()["rows"])
    assert sorted((x["model"], x["symbol"]) for x in lab.board()["rows"]) == [
        ("01_trend_calm", "BANKNIFTY"), ("01_trend_calm", "NIFTY")]
    assert set(r["seconds"]) >= {"grid", "walk_forward", "jitter", "total"}


def test_robustness_counts_every_visible_result(robust):
    lab, r, before = robust
    t = r["trials_added"]["NIFTY"]
    jit = {json.dumps(d["settings"], sort_keys=True) for d in r["jitter"]["draws"]}
    assert t["before"] == before["NIFTY"] == 0
    assert t["grid"] == 63 and t["walk_forward"] == 7 and 1 <= t["jitter"] <= len(jit)
    assert t["run"] == 1 and t["after"] == 63 + 7 + t["jitter"] + 1
    assert lab.ledger.count("NIFTY") == t["after"]
    assert r["run"]["trials"]["n"] == t["after"]
    assert r["trials_added"]["BANKNIFTY"] == {"before": 0, "run": 1, "after": 1}
    assert r["cross"]["trials"]["n"] == 1
    sha = r["code_sha256"]
    fps = lab.ledger._bucket("NSE:NIFTY")
    mk = {"costs": "market"}
    cell = {"kind": "lab-grid", "model": "01_trend_calm", "code": sha, "symbol": "NIFTY",
            "split": "2020-01-01", "settings": {"trend": 125, "volwin": 35}, **mk}
    assert _fp(cell) in fps
    assert _fp({k: v for k, v in cell.items() if k != "costs"}) not in fps
    wf = {"kind": "lab-wf", "model": "01_trend_calm", "code": sha, "symbol": "NIFTY", **mk,
          "is_years": 3, "oos_months": 12, "anchored": True, "x": "trend", "y": "volwin",
          "ranges": {"trend": r["grid"]["xs"], "volwin": r["grid"]["ys"]}, "held": {}}
    assert _fp(wf) in fps and _fp({**wf, "anchored": False}) in fps
    draw = r["jitter"]["draws"][0]["settings"]
    assert _fp({"kind": "lab-jitter", "model": "01_trend_calm", "code": sha, "symbol": "NIFTY",
                "split": "2020-01-01", "settings": draw, **mk}) in fps


def test_robustness_rerun_adds_no_trials_and_floors_a_lost_ledger(robust):
    lab, r, _ = robust
    n = lab.ledger.count("NIFTY")
    again = lab.robustness("01_trend_calm", "NIFTY")
    assert lab.ledger.count("NIFTY") == n
    assert again["trials_added"]["NIFTY"]["after"] == n
    assert {k: v for k, v in again["trials_added"]["NIFTY"].items() if k not in ("before", "after")} \
        == {"grid": 0, "walk_forward": 0, "jitter": 0, "run": 0}
    assert lab.robustness_latest("01_trend_calm", "NIFTY")["id"] == again["id"] != r["id"]
    fresh = Lab(lab.root, lab.provider, TrialLedger(), lab.archive)
    t = fresh.board()["symbols"]["NIFTY"]["trials"]
    assert t["set_by"] == "runs" and t["n"] == n


def test_robustness_dsr_counts_the_search(robust):
    lab, r, _ = robust
    run = r["run"]
    dsr = next(f for f in r["funnel"] if f["step"] == "deflated Sharpe > 0.95")
    assert str(run["trials"]["n"]) in dsr["detail"]
    assert dsr["passed"] == (run["dsr"] > 0.95)


def test_saved_funnel_is_judged_at_todays_trial_count(tmp_path):
    lab = _lab(tmp_path)
    a = lab.robustness("01_trend_calm", "NIFTY")
    n_then = a["run"]["trials"]["n"]
    lab.robustness("02_donchian", "NIFTY")
    n_now = lab.ledger.count("NIFTY")
    assert n_now > n_then
    late = lab.robustness_latest("01_trend_calm", "NIFTY")
    assert late["id"] == a["id"] and late["run_at_run"] == a["run_at_run"]
    assert late["run_at_run"]["trials"]["n"] == n_then
    assert late["funnel_at_run"] == a["funnel_at_run"] and late["verdict_at_run"] == a["verdict_at_run"]
    row = next(r for r in lab.board()["rows"]
               if r["model"] == "01_trend_calm" and r["symbol"] == "NIFTY")
    assert late["run"]["trials"]["n"] == row["trials"]["n"] == n_now
    assert late["run"]["dsr"] == pytest.approx(row["dsr"]) and late["run"]["passes"] == row["passes"]
    dsr = next(f for f in late["funnel"] if f["step"] == "deflated Sharpe > 0.95")
    assert f"at {n_now} trials" in dsr["detail"] and dsr["passed"] == (row["dsr"] > 0.95)
    if not row["passes"]:
        assert "all" not in late["verdict"]
    assert late["survived"] == sum(f["survives"] for f in late["funnel"])
    assert late["cross"]["trials"]["n"] == lab.board()["symbols"]["BANKNIFTY"]["trials"]["n"]


def test_saved_funnel_reads_pbo_by_todays_rule(tmp_path):
    lab = _lab(tmp_path)
    r = lab.robustness("01_trend_calm", "NIFTY")
    p = lab.root / "robust" / f"{r['id']}.json"
    old = json.loads(p.read_text())
    old["pbo"] = {**old["pbo"], "pbo": 0.4, "verdict": "unlikely to be overfit (old rule)"}
    for f in old["funnel"]:
        f.update(passed=True, status="pass", survives=True)
    old["survived"], old["verdict"] = 10, "survives all 10 checks"
    p.write_text(json.dumps(old))
    late = lab.robustness_latest("01_trend_calm", "NIFTY")
    pb = next(f for f in late["funnel"] if f["step"] == "PBO < 0.3")
    assert pb["status"] == "fail" and late["pbo"]["verdict"].startswith("near a coin flip")
    assert late["verdict"] != "survives all 10 checks" and late["verdict_at_run"] == old["verdict"]


def test_robustness_too_coarse_to_jitter_is_not_measured(tmp_path):
    lab = _lab(tmp_path)
    lab.save("coarse", "# hypothesis: a fast average above a slow one keeps rising\n"
                       "# setting: fast = 3 range 2..4 step 1\n"
                       "# setting: slow = 4 range 2..6 step 1\n"
                       "long_when(sma(close, fast) > sma(close, slow))\n"
                       "exit_when(sma(close, fast) < sma(close, slow))\n")
    r = lab.robustness("coarse", "NIFTY")
    j = r["jitter"]
    assert j["distinct"] == len(j["draws"]) < 10
    assert r["trials_added"]["NIFTY"]["jitter"] == j["distinct"]
    step = next(f for f in r["funnel"] if f["step"] == "jitter keeps test Sharpe positive")
    assert step["status"] == "n/a" and "settings too coarse" in step["detail"]
    late = lab.robustness_latest("coarse", "NIFTY")
    assert next(f for f in late["funnel"] if f["step"] == step["step"])["status"] == "n/a"


def test_robustness_without_settings_reports_what_it_cannot_measure(tmp_path):
    lab = _lab(tmp_path)
    r = lab.robustness("06_three_down", "BANKNIFTY")
    json.dumps(r, allow_nan=False)
    assert r["grid"] is None and r["plateau"] is None and r["pbo"] is None
    assert r["walk_forward"] is None and r["jitter"] is None
    assert "needs two" in r["map_note"]
    assert r["trade_mc"]["n_trades"] > 0 and r["random_entry"]["p"] is not None
    assert r["cross"]["symbol"] == "NIFTY"
    by = {f["step"]: f for f in r["funnel"]}
    for step in ("not an isolated peak", "PBO < 0.3", "walk-forward efficiency >= 0.5",
                 "jitter keeps test Sharpe positive"):
        assert by[step]["status"] == "n/a" and by[step]["survives"] is False
        assert "not measured" in by[step]["detail"] and "0 settings" in by[step]["detail"]
    assert r["trials_added"]["BANKNIFTY"] == {"before": 0, "grid": 0, "walk_forward": 0,
                                              "jitter": 0, "run": 1, "after": 1}


def test_robustness_axes_and_held_settings(tmp_path):
    lab = _lab(tmp_path)
    code = ("# hypothesis: a fast average above a slow one keeps rising\n"
            "# setting: fast = 20 range 10..30 step 10\n"
            "# setting: slow = 100 range 80..120 step 20\n"
            "# setting: lag = 1 range 1..2 step 1\n"
            "long_when(shift(sma(close, fast), lag) > sma(close, slow))\n"
            "exit_when(shift(sma(close, fast), lag) < sma(close, slow))\n")
    lab.save("three", code)
    r = lab.robustness("three", "NIFTY", x="slow", y="lag")
    assert (r["x"], r["y"], r["held"]) == ("slow", "lag", {"fast": 20})
    assert "fast" in r["map_note"] and "held" in r["map_note"]
    assert r["grid"]["cells"] == 6 and r["trials_added"]["NIFTY"]["grid"] == 6
    assert set(r["jitter"]["draws"][0]["settings"]) == {"fast", "slow", "lag"}
    only_y = lab.robustness("three", "NIFTY", y="fast")
    assert (only_y["x"], only_y["y"]) == ("slow", "fast")
    for bad in ({"x": "nope"}, {"x": "fast", "y": "fast"}):
        with pytest.raises(ValueError):
            lab.robustness("three", "NIFTY", **bad)


def test_robustness_refusals(tmp_path):
    from shunkan.lab.lab import NoHypothesis, UnknownModel, UnknownRun

    lab = _lab(tmp_path)
    lab.save("bare", "long_when(close > sma(close, 50))\nexit_when(close < sma(close, 50))\n")
    with pytest.raises(NoHypothesis):
        lab.robustness("bare", "NIFTY")
    with pytest.raises(UnknownModel):
        lab.robustness("nope", "NIFTY")
    with pytest.raises(ValueError):
        lab.robustness("01_trend_calm", "NIFTY", split="1990-01-01")
    for args in (("01_trend_calm", "NIFTY"), ("../x", "NIFTY"), ("01_trend_calm", "../x")):
        with pytest.raises(UnknownRun):
            lab.robustness_latest(*args)
    assert lab.ledger.count("NIFTY") == 0


def test_robustness_with_one_setting_still_jitters(tmp_path):
    lab = _lab(tmp_path)
    lab.save("one", "# hypothesis: closes above the average keep rising\n"
                    "# setting: n = 50 range 30..70 step 10\n"
                    "long_when(close > sma(close, n))\nexit_when(close < sma(close, n))\n")
    r = lab.robustness("one", "NIFTY")
    assert r["grid"] is None and "1 setting;" in r["map_note"]
    assert r["jitter"]["n"] == 50 and r["trials_added"]["NIFTY"]["jitter"] >= 1
    by = {f["step"]: f for f in r["funnel"]}
    assert by["jitter keeps test Sharpe positive"]["status"] in ("pass", "fail")
    assert "1 setting;" in by["PBO < 0.3"]["detail"]


def test_models_list_declared_settings_and_survive_a_bad_one(tmp_path):
    lab = _lab(tmp_path)
    m = lab.save("bad", "# hypothesis: x\n# setting: n = 50 range 70..30 step 10\n"
                        "long_when(close > sma(close, 50))\nexit_when(close < sma(close, 50))\n")
    assert m["settings"] == [] and any("setting" in w for w in m["lint"])
    one = lab.save("one", "# hypothesis: x\n# setting: n = 50 range 30..70 step 10\n"
                          "long_when(close > sma(close, n))\nexit_when(close < sma(close, n))\n")
    assert one["settings"] == [{"name": "n", "default": 50, "lo": 30, "hi": 70, "step": 10,
                                "values": [30, 40, 50, 60, 70], "int": True}]


# -- any market --------------------------------------------------------------------------------


class Many:
    """A feed that serves fixed bars per Yahoo ticker and records what it was asked."""
    history_source = "test-feed"

    def __init__(self, frames):
        self.frames, self.calls = frames, []

    def history(self, symbol, period="1y", interval="1d"):
        from shunkan.data.provider import NoData
        from shunkan.markets import normalize_symbol

        self.calls.append(symbol)
        if normalize_symbol(symbol) not in self.frames:
            raise NoData(f"No data returned for {symbol!r}")
        return self.frames[normalize_symbol(symbol)]


def _stored(lab, name, df, captured, source="yahoo"):
    lab.archive.root.mkdir(parents=True, exist_ok=True)
    raw = df.reset_index(names="date").assign(source=source, captured_at=captured)
    raw.to_parquet(lab.archive._path(name), index=False)


def test_reliance_and_reliance_ns_read_one_long_history_and_count_once(tmp_path):
    lab = _lab(tmp_path, provider=NoFeed())
    full = _bars(date.today() - timedelta(days=1), 3000, seed=4)
    _stored(lab, "RELIANCE", full.iloc[:2700], "2025-08-01T00:00:00+00:00")
    _stored(lab, "RELIANCE.NS", full.iloc[-316:], "2026-11-20T00:00:00+00:00")
    a, _ = lab.history("RELIANCE.NS")
    b, note = lab.history("RELIANCE")
    assert len(a) == len(b) == 3000 and a.equals(b) and "store" in note
    lab.save("m", MODEL)
    r1 = lab.run("m", ("RELIANCE.NS",))[0]
    r2 = lab.run("m", ("NSE:RELIANCE",))[0]
    assert r1["symbol"] == r2["symbol"] == "RELIANCE" and r1["instrument"] == "NSE:RELIANCE"
    assert r1["data"]["days"] == 3000 and r1["currency"] == "INR" and r1["periods_per_year"] == 252
    assert lab.ledger.count("RELIANCE") == 1 and r2["trials"]["n"] == 1
    rows = lab.board()["rows"]
    assert [(r["symbol"], r["instrument"]) for r in rows] == [("RELIANCE", "NSE:RELIANCE")]


def test_old_runs_under_another_spelling_join_the_instrument(tmp_path):
    lab = _lab(tmp_path)
    lab.save("m", MODEL)
    lab.run("m", symbols=("NIFTY",))
    text = (tmp_path / "lab" / "runs.jsonl").read_text()
    (tmp_path / "lab" / "runs.jsonl").write_text(text.replace('"symbol":"NSE:NIFTY"',
                                                              '"symbol":"^NSEI"'))
    b = lab.board()
    assert [(r["symbol"], r["instrument"]) for r in b["rows"]] == [("NIFTY", "NSE:NIFTY")]
    assert b["symbols"]["NIFTY"]["trials"]["runs_n"] == 1


def test_crypto_annualises_over_365_days(tmp_path):
    from shunkan.analytics import stats

    btc = _bars(date.today(), 2600, seed=5)
    lab = _lab(tmp_path, provider=Many({"BTC-USD": btc}))
    lab.save("m", MODEL)
    r = lab.run("m", ("BTC-USD",))[0]
    assert r["instrument"] == "CRYPTO:BTC-USD" and r["periods_per_year"] == 365
    assert r["currency"] == "USD"
    ret = lab._returns(r["id"])["ret"]
    assert r["test_sharpe"] == pytest.approx(stats.sharpe(ret, periods_per_year=365))
    assert r["test_sharpe"] == pytest.approx(stats.sharpe(ret) * (365 / 252) ** 0.5)
    assert r["test"]["cagr"] == pytest.approx(stats.cagr(
        (1 + ret).cumprod(), 365), rel=1e-6)
    b = lab.board()
    assert b["symbols"]["BTC-USD"]["periods_per_year"] == 365
    assert b["rows"][0]["dsr"] == pytest.approx(r["dsr"])


def test_robustness_annualises_by_the_market(tmp_path):
    btc = _bars(date.today(), 2600, seed=5)
    eth = _bars(date.today(), 2600, seed=6)
    lab = _lab(tmp_path, provider=Many({"BTC-USD": btc, "ETH-USD": eth}))
    r = lab.robustness("01_trend_calm", "BTC-USD")
    assert r["cross"]["symbol"] == "ETH-USD" and r["periods_per_year"] == 365
    g = r["grid"]
    run = r["run"]
    i, j = g["default"]["i"], g["default"]["j"]
    assert g["test_sharpe"][i][j] == pytest.approx(run["test_sharpe"], rel=1e-9)
    assert r["random_entry"]["model_sharpe"] == pytest.approx(run["test_sharpe"], rel=1e-9)


def test_us_symbols_never_try_an_indian_listing(tmp_path, monkeypatch):
    from shunkan import markets

    aapl = _bars(date.today(), 2000, seed=7, market="US")
    feed = Many({"AAPL": aapl})
    lab = _lab(tmp_path, provider=feed)
    _nse_master(lab, ["INFY"])
    lab.save("m", MODEL)
    r = lab.run("m", ("US:AAPL",))[0]
    assert feed.calls == ["US:AAPL"] and r["symbol"] == "US:AAPL" and r["currency"] == "USD"
    assert (tmp_path / "store" / "history" / "US_AAPL.parquet").exists()
    bare = lab.run("m", ("AAPL",))[0]
    assert (bare["symbol"], bare["instrument"]) == ("US:AAPL", "US:AAPL")
    assert feed.calls == ["US:AAPL"]
    monkeypatch.setattr(markets, "home_market", lambda: "US")
    again = lab.run("m", ("AAPL",))[0]
    assert again["symbol"] == "AAPL" and again["instrument"] == "US:AAPL"
    assert lab.ledger.count("US:AAPL") == 1 and again["trials"]["n"] == 1


def test_equals_and_colon_tickers_are_accepted(tmp_path):
    lab = _lab(tmp_path, provider=Many({"GC=F": _bars(date.today(), 1800, seed=8),
                                        "EURUSD=X": _bars(date.today(), 1800, seed=9)}))
    lab.save("m", MODEL)
    gold, fx = lab.run("m", ("GC=F", "FX:EURUSD"))
    assert (gold["symbol"], gold["instrument"]) == ("GC=F", "FUT:GC")
    assert (fx["symbol"], fx["instrument"], fx["periods_per_year"]) == (
        "EURUSD=X", "FX:EURUSD", 260)
    for bad in ("GC F", "../x", "MARS:X", "A" * 31):
        with pytest.raises(ValueError):
            lab.run("m", (bad,))


def test_cross_check_is_the_users_pick_else_the_peer(tmp_path):
    lab = _lab(tmp_path)
    mine = lab.robustness("05_golden_cross", "NIFTY", cross="^GSPC")
    assert mine["cross"]["symbol"] == "^GSPC" and mine["cross"]["instrument"] == "US:^GSPC"
    assert "^GSPC" in mine["funnel"][-1]["detail"]
    assert set(mine["trials_added"]) == {"NIFTY", "^GSPC"}
    peer = lab.robustness("05_golden_cross", "^GSPC")
    assert peer["cross"]["symbol"] == "^IXIC"
    assert lab.robustness_latest("05_golden_cross", "NIFTY")["cross"]["symbol"] == "^GSPC"
    with pytest.raises(ValueError, match="another instrument"):
        lab.robustness("05_golden_cross", "NIFTY", cross="^NSEI")


def test_short_build_history_offers_a_split_that_is_a_new_trial(tmp_path):
    from shunkan.lab.lab import ShortBuild

    young = _bars(date.today(), 1300, seed=10)
    lab = _lab(tmp_path, provider=Many({"ZOMATO.NS": young, "^NSEI": young}))
    lab.save("m", MODEL)
    first = lab.run("m", ("ZOMATO",), split=str(young.index[0].date()))[0]
    assert first["split_offer"] == str(young.index[int(1300 * 0.6)].date())
    with pytest.raises(ShortBuild) as e:
        lab.robustness("05_golden_cross", "ZOMATO", split=str(young.index[100].date()))
    offer = e.value.offer
    assert offer == first["split_offer"] and offer in str(e.value)
    assert lab.split_info("ZOMATO", str(young.index[100].date()))["offer"] == offer
    n = lab.ledger.count("ZOMATO")
    lab.run("m", ("ZOMATO",), split=offer)
    assert lab.ledger.count("ZOMATO") == n + 1
    assert lab.robustness("05_golden_cross", "ZOMATO", split=offer)["split"] == offer


def test_defaults_come_from_the_home_market(tmp_path, monkeypatch):
    from shunkan import markets

    frames = {"^GSPC": _bars(date.today(), 2000, seed=11, market="US"),
              "^IXIC": _bars(date.today(), 2000, 12, market="US")}
    lab = _lab(tmp_path, provider=Many(frames))
    lab.save("m", MODEL)
    monkeypatch.setattr(markets, "home_market", lambda: "US")
    assert [r["symbol"] for r in lab.run("m")] == ["^GSPC", "^IXIC"]


def test_bare_symbol_runs_on_the_first_market_that_lists_it(tmp_path):
    feed = Many({"AAPL": _bars(date.today(), 1800, seed=21, market="US"),
                 "INFY": _bars(date.today(), 1800, seed=22, market="US"),
                 "INFY.NS": _bars(date.today(), 1800, seed=23)})
    lab = _lab(tmp_path, provider=feed)
    _nse_master(lab, ["INFY", "RELIANCE"])
    lab.save("m", MODEL)
    r = lab.run("m", ("AAPL",))[0]
    assert (r["symbol"], r["instrument"], r["market"], r["currency"]) == (
        "US:AAPL", "US:AAPL", "US", "USD")
    assert "NSE" in r["resolved"] and "US" in r["resolved"] and "contract master" in r["resolved"]
    assert feed.calls == ["US:AAPL"]
    lab.run("m", ("AAPL",))
    assert lab.instrument("aapl").id == "US:AAPL" and feed.calls == ["US:AAPL"]
    infy = lab.run("m", ("INFY",))[0]
    assert infy["instrument"] == "NSE:INFY" and infy["currency"] == "INR"
    assert lab.instrument("US:INFY").id == "US:INFY" and lab.instrument("US:INFY").note is None
    assert feed.calls[1:] == ["NSE:INFY"]


def test_an_empty_answer_never_moves_a_bare_ticker(tmp_path):
    feed = Many({"HAL": _us_aapl(seed=61)})
    lab = _lab(tmp_path, provider=feed)
    i = lab.instrument("HAL")
    assert i.id == "NSE:HAL" and "could not check whether NSE lists it" in i.note
    assert "empty answer" in i.note and "US:HAL" in i.note
    assert feed.calls == ["NSE:HAL"]
    lab.instrument("HAL")
    assert feed.calls == ["NSE:HAL"]
    with pytest.raises(ValueError, match="US:HAL"):
        lab.history("HAL")


def test_bare_symbol_listed_in_the_store_needs_no_provider(tmp_path):
    lab = _lab(tmp_path, provider=NoFeed())
    _stored(lab, "NSE_ZZQX", _bars(date.today(), 400, seed=24), "2026-11-20T00:00:00+00:00")
    i = lab.instrument("ZZQX")
    assert i.id == "NSE:ZZQX" and "NSE" in i.note
    off = _lab(tmp_path / "off")
    j = off.instrument("ZZQX")
    assert j.id == "NSE:ZZQX" and "no market lists" in j.note


# -- rows that are not the instrument's ----------------------------------------------------------


def _nse_infy(seed=31):
    from shunkan.markets import rules

    days = rules.sessions("NSE", "2019-01-01", date.today() - timedelta(days=1))
    rng = np.random.default_rng(seed)
    c = 1500 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, len(days))))
    good = pd.DataFrame({"date": days, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": 1e6, "source": "yahoo", "captured_at": "2026-11-22T19:59:55+00:00"})
    shut = [d for d in pd.date_range("2025-01-01", days[-1])
            if d.weekday() < 5 and (rules.closed("NSE", d) or "").find("Muhurat") < 0
            and rules.closed("NSE", d)][:16]
    usd = 15 * np.exp(np.random.default_rng(seed + 1).normal(0, 0.01, len(shut)))
    adr = pd.DataFrame({"date": shut, "open": usd, "high": usd * 1.01, "low": usd * 0.99,
                        "close": usd, "volume": 1e7, "source": "yahoo",
                        "captured_at": "2026-09-20T02:38:30+00:00"})
    dirty = pd.concat([good, adr]).sort_values("date").reset_index(drop=True)
    return good, dirty, shut


def data_audit_screen(market, raw):
    from shunkan.lab.audit import screen

    return screen(market, raw)


def test_usd_rows_on_indian_holidays_are_never_scored(tmp_path):
    from shunkan.analytics import stats

    good, dirty, shut = _nse_infy()
    assert len(shut) == 16
    lab, clean_lab = _lab(tmp_path / "a", provider=NoFeed()), _lab(tmp_path / "b", provider=NoFeed())
    for lb, df in ((lab, dirty), (clean_lab, good)):
        lb.archive.root.mkdir(parents=True, exist_ok=True)
        df.to_parquet(lb.archive._path("INFY"), index=False)
        lb.archive.mark_full("NSE:INFY")
    before = pd.read_parquet(lab.archive._path("INFY"))
    px, note = lab.history("INFY")
    assert len(px) == len(good) and np.allclose(px["close"].to_numpy(), good["close"].to_numpy())
    assert "dropped 16 rows" in note and "not NSE's listing" in note
    assert str(shut[0].date()) in note and "store is unchanged" in note
    assert pd.read_parquet(lab.archive._path("INFY")).equals(before)
    r = lab.run("01_trend_calm", ("INFY",), split="2023-01-01")[0]
    c = clean_lab.run("01_trend_calm", ("INFY",), split="2023-01-01")[0]
    vol = stats.volatility(lab._returns(r["id"])["bar"])
    assert vol < 0.5 and vol == pytest.approx(stats.volatility(clean_lab._returns(c["id"])["bar"]))
    assert r["dsr"] == pytest.approx(c["dsr"]) and r["test_sharpe"] == pytest.approx(c["test_sharpe"])
    assert r["data"]["screened"]["foreign"] == 16 and "dropped 16" in r["data"]["note"]
    a = lab.audit("INFY")
    assert a["off_calendar_rows"]["count"] == 16 and a["lab_screen"]["dropped"] == 16
    assert a["lab_screen"]["foreign"][0]["dates"][0] == str(shut[0].date())
    only, rep = data_audit_screen("NSE", dirty.assign(close=np.where(dirty["close"] < 100, 1450.0,
                                                                     dirty["close"])))
    assert len(only) == len(good) and [r["date"] for r in rep["closed_days"]][:1] == [
        str(shut[0].date())] and len(rep["closed_days"]) == 16


def test_an_older_capture_a_newer_one_omits_is_left_out(tmp_path):
    lab = _lab(tmp_path, provider=NoFeed())
    good, _, _ = _nse_infy(seed=33)
    old = good.iloc[-300:].copy()
    old["captured_at"] = "2026-09-27T18:40:05+00:00"
    new = good.iloc[-250:].copy()
    gone = new.iloc[[40, 41]]
    new = new.drop(gone.index)
    both = pd.concat([old[~old["date"].isin(new["date"])], new]).sort_values("date")
    lab.archive.root.mkdir(parents=True, exist_ok=True)
    both.to_parquet(lab.archive._path("NSE_INFY"), index=False)
    lab.archive.mark_full("NSE:INFY")
    px, note = lab.history("NSE:INFY")
    assert not px.index.isin(gone["date"]).any() and len(px) == 298
    assert "2 older-capture rows a newer capture omits" in note
    assert str(gone["date"].iloc[0].date()) in note


# -- a fresh store is not a full history ---------------------------------------------------------


class Broken:
    history_source = "test-feed"

    def __init__(self):
        self.calls = []

    def history(self, symbol, period="1y", interval="1d"):
        self.calls.append((symbol, period))
        raise RuntimeError("source down")


def test_a_fresh_one_year_store_is_replaced_by_the_full_history_once(tmp_path):
    full = _bars(date.today(), 5000, seed=41)
    feed = Feed(full)
    lab = _lab(tmp_path, provider=feed)
    lab.archive.upsert("RELIANCE", full.iloc[-250:], "yahoo")
    df, note = lab.history("RELIANCE")
    assert feed.calls == [("NSE:RELIANCE", "max")] and len(df) == 5000
    assert "NSE:RELIANCE" in json.loads((tmp_path / "store" / "history" / "_full.json").read_text())
    df2, note2 = lab.history("RELIANCE")
    assert feed.calls == [("NSE:RELIANCE", "max")] and len(df2) == 5000 and "store" in note2


def test_a_failed_full_fetch_says_the_store_is_short(tmp_path):
    feed = Broken()
    lab = _lab(tmp_path, provider=feed)
    lab.archive.upsert("RELIANCE", _bars(date.today(), 250, seed=42), "yahoo")
    df, note = lab.history("RELIANCE")
    assert len(df) == 250 and feed.calls == [("NSE:RELIANCE", "max")]
    assert "only 250 days; full history not fetched: source down" in note
    assert not (tmp_path / "store" / "history" / "_full.json").exists()


def test_a_max_upsert_marks_the_instrument_full(tmp_path):
    a = HistoryArchive(tmp_path / "store")
    a.upsert("RELIANCE.NS", _bars(date.today(), 30), "yahoo", full=True)
    a.upsert("INFY", _bars(date.today(), 30), "yahoo")
    assert set(a.full()) == {"NSE:RELIANCE"}


# -- a store file must be the listing it is read as -----------------------------------------------


def _us_aapl(n=1500, seed=51):
    usd = _bars(date.today(), n, seed=seed, market="US") * 0.5
    return usd.assign(volume=1e7)


def _nse_master(lab, codes):
    d = lab.archive.root.parent / "instruments" / "NSE"
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"tradingsymbol": codes, "segment": "NSE"}).to_parquet(
        d / f"{date.today().isoformat()}.parquet")


def test_a_us_series_in_a_bare_file_is_not_read_as_nse(tmp_path):
    lab = _lab(tmp_path, provider=Broken())
    _stored(lab, "AAPL", _us_aapl(), "2026-09-20T02:38:30+00:00")
    i = lab.instrument("AAPL")
    assert "listed on the home market" not in (i.note or "")
    with pytest.raises(ValueError, match="AAPL") as e:
        lab.history("NSE:AAPL")
    assert "US calendar" in str(e.value)


def test_nse_contract_master_decides_a_bare_ticker(tmp_path):
    feed = Many({"AAPL": _us_aapl()})
    lab = _lab(tmp_path, provider=feed)
    _nse_master(lab, ["INFY", "RELIANCE"])
    _stored(lab, "AAPL", _us_aapl(), "2026-09-20T02:38:30+00:00")
    i = lab.instrument("AAPL")
    assert i.id == "US:AAPL" and "contract master" in i.note
    assert "NSE:AAPL" not in feed.calls
    j = lab.instrument("INFY")
    assert j.id == "NSE:INFY" and "contract master" in j.note and "NSE:INFY" not in feed.calls


def test_a_master_that_lands_after_an_empty_answer_decides_at_once(tmp_path):
    feed = Many({"AAPL": _us_aapl()})
    lab = _lab(tmp_path, provider=feed)
    assert lab.instrument("AAPL").id == "NSE:AAPL"
    _nse_master(lab, ["INFY", "RELIANCE"])
    i = lab.instrument("AAPL")
    assert i.id == "US:AAPL" and "contract master" in i.note


def test_a_capture_on_another_markets_calendar_is_left_out(tmp_path):
    from shunkan.lab.audit import screen

    good, _, _ = _nse_infy(seed=52)
    adr = _bars(date.today(), 250, seed=53, market="US").reset_index(names="date")
    adr = adr.assign(close=adr["close"] * 0.15, source="yahoo", captured_at="2026-11-25T00:00:00+00:00")
    both = pd.concat([good[~good["date"].isin(adr["date"])], adr]).sort_values("date")
    kept, rep = screen("NSE", both)
    assert [f["captured_at"] for f in rep["foreign"]] == ["2026-11-25T00:00:00+00:00"]
    assert "US calendar" in rep["foreign"][0]["why"]
    assert kept["close"].min() > 100 and rep["omitted"] == []
    tiny = good.copy()
    k = tiny.index[-30]
    tiny.loc[k, ["open", "high", "low", "close", "captured_at"]] = [15.0, 15.2, 14.8, 15.0,
                                                                   "2026-09-20T02:38:30+00:00"]
    kept, rep = screen("NSE", tiny)
    assert len(kept) == len(good) - 1 and "x the neighbouring captures" in rep["foreign"][0]["why"]
