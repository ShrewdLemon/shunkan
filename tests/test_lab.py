import json
import tomllib
from datetime import date, timedelta
from importlib import resources
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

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


def _bars(end: date, n: int, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp(end), periods=n)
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
                                  "/tmp/x", "a\\b"])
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
    finite = [d for d in dsrs if d is not None]
    assert finite == sorted(finite, reverse=True) and dsrs[:len(finite)] == finite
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
    lab.archive.upsert("^NSEI", _bars(date.today() - timedelta(days=1), 300), "yahoo/nse")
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
    assert feed.calls == [("^NSEBANK", "max")]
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
