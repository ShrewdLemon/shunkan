import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import shunkan.server.api as api
from shunkan.config import APP_DIR

MODEL = """# hypothesis: closes above the 50-day average keep rising
long_when(close > sma(close, 50))
exit_when(close < sma(close, 50))
"""
NO_HYP = "long_when(close > sma(close, 50))\nexit_when(close < sma(close, 50))\n"


@pytest.fixture
def client():
    return TestClient(api.create_app(plugins=[]))


def _gate(body):
    assert body["synthetic"] is True
    assert "Synthetic prices" in body["data_note"]
    assert body["prov"]["formula"]
    assert body["prov"]["caveat"]


def test_models_listed_with_tag(client):
    r = client.get("/api/lab/models")
    assert r.status_code == 200
    body = r.json()
    _gate(body)
    names = [m["name"] for m in body["models"]]
    assert names[0] == "01_trend_calm" and len(names) == 6
    assert all(m["hypothesis"] for m in body["models"])


def test_offline_lab_never_touches_app_dir(client):
    client.get("/api/lab/models")
    client.post("/api/lab/run", json={"model": "05_golden_cross"})
    assert not (APP_DIR / "lab").exists()


def test_save_and_bad_name(client):
    r = client.put("/api/lab/models/my_sma", json={"code": MODEL})
    assert r.status_code == 200
    _gate(r.json())
    assert r.json()["model"]["hypothesis"] == "closes above the 50-day average keep rising"
    assert "my_sma" in [m["name"] for m in client.get("/api/lab/models").json()["models"]]
    for bad in ("Bad-Name", "a" * 41, "..%2Fx"):
        r = client.put(f"/api/lab/models/{bad}", json={"code": MODEL})
        assert r.status_code in (400, 404), bad
    assert client.put("/api/lab/models/Bad", json={"code": MODEL}).status_code == 400


def test_run_refuses_without_hypothesis(client):
    client.put("/api/lab/models/blind", json={"code": NO_HYP})
    r = client.post("/api/lab/run", json={"model": "blind"})
    assert r.status_code == 422
    assert "hypothesis" in r.json()["detail"]
    assert client.get("/api/lab/board").json()["board"]["rows"] == []


def test_run_unknown_model_and_bad_inputs(client):
    assert client.post("/api/lab/run", json={"model": "nope"}).status_code == 404
    assert client.post("/api/lab/run", json={"model": "05_golden_cross",
                                             "symbols": ["NI FTY"]}).status_code == 400
    assert client.post("/api/lab/run", json={"model": "05_golden_cross",
                                             "split": "soon"}).status_code == 400
    assert client.post("/api/lab/run", json={"model": "05_golden_cross",
                                             "symbols": []}).status_code == 422


def test_run_returns_runs_and_board(client):
    client.put("/api/lab/models/my_sma", json={"code": MODEL})
    r = client.post("/api/lab/run", json={"model": "my_sma"})
    assert r.status_code == 200
    body = r.json()
    _gate(body)
    assert [x["symbol"] for x in body["runs"]] == ["NIFTY", "BANKNIFTY"]
    assert all(x["data"]["synthetic"] for x in body["runs"])
    rows = body["board"]["rows"]
    assert {(x["model"], x["symbol"]) for x in rows} == {("my_sma", "NIFTY"), ("my_sma", "BANKNIFTY")}
    assert body["board"]["symbols"]["NIFTY"]["trials"]["n"] == 1
    assert {i["name"] for i in body["prov"]["inputs"]} >= {"NIFTY trials", "BANKNIFTY trials"}


def test_one_symbol_and_split(client):
    r = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["NIFTY"],
                                          "split": "2018-01-01"})
    assert r.status_code == 200
    [run] = r.json()["runs"]
    assert run["symbol"] == "NIFTY" and run["split"] == "2018-01-01"


def test_lab_trials_count_with_app_backtests(client):
    client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["NIFTY"]})
    v = client.post("/api/backtest", json={"symbol": "NIFTY", "mode": "validate"}).json()
    assert v["trials"]["n"] == 2
    board = client.get("/api/lab/board").json()["board"]
    assert board["symbols"]["NIFTY"]["trials"]["n"] == 2


def test_index_spellings_count_once_across_the_app(client):
    client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["NIFTY"]})
    r = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["^NSEI"]}).json()
    assert r["runs"][0]["symbol"] == "NIFTY" and r["runs"][0]["trials"]["n"] == 1
    assert [x["symbol"] for x in r["board"]["rows"]] == ["NIFTY"]
    names = {i["name"] for i in r["prov"]["inputs"]}
    assert "NIFTY trials" in names and "^NSEI trials" not in names
    v = client.post("/api/backtest", json={"symbol": "^NSEI", "mode": "validate"}).json()
    assert v["trials"]["n"] == 2
    v = client.post("/api/backtest", json={"symbol": "NIFTY50", "mode": "validate"}).json()
    assert v["trials"]["n"] == 2
    assert client.get("/api/lab/board").json()["board"]["symbols"]["NIFTY"]["trials"]["n"] == 2


def test_models_api_carries_code_hash(client):
    import hashlib

    ms = client.get("/api/lab/models").json()["models"]
    assert all(m["code_sha256"] == hashlib.sha256(m["code"].encode()).hexdigest() for m in ms)
    saved = client.put("/api/lab/models/my_sma", json={"code": MODEL}).json()["model"]
    assert saved["code_sha256"] == hashlib.sha256(MODEL.encode()).hexdigest()


def test_run_all_returns_board_and_skips(client):
    client.put("/api/lab/models/blind", json={"code": NO_HYP})
    client.put("/api/lab/models/minute", json={"code": "# hypothesis: x\n# bars: 1m\nlong_when(close > 0)\n"})
    r = client.post("/api/lab/run_all")
    assert r.status_code == 200
    body = r.json()
    _gate(body)
    assert len(body["ran"]) == 6
    assert [s["model"] for s in body["skipped"]] == ["blind", "minute"]
    assert "hypothesis" in body["skipped"][0]["error"]
    assert "minute-bar model" in body["skipped"][1]["error"]
    rows = body["board"]["rows"]
    assert len(rows) == 12
    dsr = [round(x["dsr"], 2) for x in rows if x["dsr"] is not None]
    assert dsr == sorted(dsr, reverse=True)
    for a, b in zip(rows, rows[1:]):
        if a["dsr"] is not None and b["dsr"] is not None and round(a["dsr"], 2) == round(b["dsr"], 2):
            assert (a["test_sharpe"] or -9) >= (b["test_sharpe"] or -9)
    assert body["board"]["gauges"]["backtests"]["value"] == 12


def test_daily_run_refuses_a_minute_bar_model(client):
    client.put("/api/lab/models/minute", json={"code": "# hypothesis: x\n# bars: 5m\nlong_when(close > 0)\n"})
    r = client.post("/api/lab/run", json={"model": "minute", "symbols": ["NIFTY"], "bars": "1d"})
    assert r.status_code == 400 and "--bars 5m" in r.json()["detail"]
    r = client.post("/api/lab/run", json={"model": "minute", "symbols": ["NIFTY"]})
    assert r.status_code == 400 and "minute bars" in r.json()["detail"]
    assert client.post("/api/lab/robustness", json={"model": "minute", "symbol": "NIFTY"}).status_code == 400
    assert client.get("/api/lab/board").json()["board"]["rows"] == []


def test_board_empty(client):
    r = client.get("/api/lab/board")
    assert r.status_code == 200
    body = r.json()
    _gate(body)
    assert body["board"]["rows"] == []


class _RealBars:
    history_source = "test-feed"

    def __init__(self):
        self.calls = 0

    def history(self, symbol, period="1y", interval="1d"):
        self.calls += 1
        n = 3000
        rng = np.random.default_rng(len(symbol))
        idx = pd.bdate_range(end=pd.Timestamp(date.today()), periods=n)
        close = 10000 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
        return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99,
                             "close": close, "volume": 1000}, index=idx)


def test_online_uses_app_dir_ledger_and_store(monkeypatch, tmp_path):
    import shunkan.store.store as store

    monkeypatch.delenv("SHUNKAN_OFFLINE", raising=False)
    monkeypatch.setattr("shunkan.data.brokers.get_broker", lambda: None)
    monkeypatch.setattr(api, "APP_DIR", tmp_path)
    monkeypatch.setattr(store, "STORE_DIR", tmp_path / "store")
    feed = _RealBars()
    monkeypatch.setattr(api, "get_provider", lambda: feed)
    c = TestClient(api.create_app(plugins=[]))
    r = c.post("/api/lab/run", json={"model": "05_golden_cross"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["synthetic"] is False
    assert "test-feed" in body["data_note"]
    assert (tmp_path / "lab" / "runs.jsonl").exists()
    assert (tmp_path / "trials.json").exists()
    stored = pd.read_parquet(tmp_path / "store" / "history" / "NSE_NIFTY.parquet")
    assert set(stored["source"]) == {"test-feed"}
    calls = feed.calls
    c.post("/api/lab/run", json={"model": "05_golden_cross"})
    assert feed.calls == calls


def test_board_leaves_curves_out_and_serves_them_per_run(client):
    r = client.post("/api/lab/run", json={"model": "05_golden_cross"}).json()
    assert all("equity" not in x for x in r["runs"] + r["board"]["rows"])
    rows = client.get("/api/lab/board").json()["board"]["rows"]
    assert rows and all("equity" not in x and "hold_equity" not in x for x in rows)
    full = client.get("/api/lab/board", params={"curves": "true"}).json()["board"]["rows"]
    assert all(x["equity"] and x["hold_equity"] for x in full)
    rid = rows[0]["id"]
    c = client.get(f"/api/lab/curves/{rid}")
    assert c.status_code == 200
    body = c.json()
    _gate(body)
    assert body["id"] == rid and body["symbol"] == rows[0]["symbol"]
    assert body["equity"] == next(x for x in full if x["id"] == rid)["equity"]
    assert len(body["equity"]) > 100 and len(body["hold_equity"]) == len(body["equity"])
    for bad in ("nope", "20991231T000000-0000abcd"):
        assert client.get(f"/api/lab/curves/{bad}").status_code == 404


def test_daily_run_all_skips_minute_bar_models_and_run_refuses_explicit_daily(client):
    from shunkan.lab import intraday

    client.put("/api/lab/models/intraday_hour", json={"code": intraday.EXAMPLES["intraday_hour"]})
    body = client.post("/api/lab/run_all", json={"symbols": ["NIFTY"]}).json()
    assert "intraday_hour" not in body["ran"] and len(body["ran"]) == 6
    skip = [s for s in body["skipped"] if s["model"] == "intraday_hour"]
    assert len(skip) == 1 and "minute-bar model" in skip[0]["error"]
    assert not any(r["model"] == "intraday_hour" for r in body["board"]["rows"])
    r = client.post("/api/lab/run", json={"model": "intraday_hour", "symbols": ["NIFTY"], "bars": "1d"})
    assert r.status_code == 400 and "'# bars: 1m'" in r.json()["detail"]


def test_run_all_board_is_lean(client):
    body = client.post("/api/lab/run_all").json()
    assert len(body["board"]["rows"]) == 12
    assert all("equity" not in x for x in body["board"]["rows"])
    assert len(client.get("/api/lab/board").content) < 120_000


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_lab_view_renders_the_real_board(client, tmp_path):
    body = client.post("/api/lab/run_all").json()
    fixture = tmp_path / "board.json"
    fixture.write_text(json.dumps(body))
    js = Path(__file__).parent / "lab_render_test.js"
    out = subprocess.run(["node", str(js), str(fixture)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def test_robustness_post_and_get(client):
    assert client.get("/api/lab/robustness/01_trend_calm/NIFTY").status_code == 404
    r = client.post("/api/lab/robustness", json={"model": "01_trend_calm", "symbol": "NIFTY"})
    assert r.status_code == 200, r.text
    body = r.json()
    _gate(body)
    rob = body["robustness"]
    for k in ("id", "kind", "model", "symbol", "split", "settings", "x", "y", "held", "map_note",
              "run", "grid", "plateau", "pbo", "walk_forward", "trade_mc", "random_entry",
              "jitter", "cross", "funnel", "survived", "verdict", "trials_added", "seconds"):
        assert k in rob, k
    assert len(rob["funnel"]) == 10
    added = rob["trials_added"]["NIFTY"]
    assert body["trials"]["NIFTY"]["n"] == added["after"] == rob["run"]["trials"]["n"]
    assert body["trials"]["BANKNIFTY"]["n"] == rob["trials_added"]["BANKNIFTY"]["after"] == 1
    names = {i["name"]: i for i in body["prov"]["inputs"]}
    assert names["NIFTY trials"]["value"] == str(added["after"])
    assert "unmeasured" in body["prov"]["formula"] and "walk-forward" in body["prov"]["method"]
    g = client.get("/api/lab/robustness/01_trend_calm/^NSEI")
    assert g.status_code == 200
    assert g.json()["robustness"] == rob and g.json()["trials"] == body["trials"]
    v = client.post("/api/backtest", json={"symbol": "NIFTY", "mode": "validate"}).json()
    assert v["trials"]["n"] == added["after"] + 1


def test_robustness_bad_requests(client):
    client.put("/api/lab/models/blind", json={"code": NO_HYP})
    assert client.post("/api/lab/robustness", json={"model": "blind", "symbol": "NIFTY"}).status_code == 422
    assert client.post("/api/lab/robustness", json={"model": "nope", "symbol": "NIFTY"}).status_code == 404
    for bad in ({"x": "nope"}, {"x": "trend", "y": "trend"}, {"split": "soon"}, {"symbol": "NI FTY"}):
        body = {"model": "01_trend_calm", "symbol": "NIFTY", **bad}
        assert client.post("/api/lab/robustness", json=body).status_code == 400, bad
    assert client.post("/api/lab/robustness", json={"model": "01_trend_calm"}).status_code == 422
    for path in ("nope/NIFTY", "01_trend_calm/NI%20FTY", "Bad/NIFTY"):
        assert client.get(f"/api/lab/robustness/{path}").status_code == 404, path


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_lab_robustness_view_renders_the_real_result(client, tmp_path):
    full = client.post("/api/lab/robustness", json={"model": "01_trend_calm", "symbol": "NIFTY"})
    bare = client.post("/api/lab/robustness", json={"model": "06_three_down", "symbol": "BANKNIFTY"})
    assert full.status_code == bare.status_code == 200
    fixture = tmp_path / "robust.json"
    fixture.write_text(json.dumps({"full": full.json(), "bare": bare.json(),
                                   "board": client.get("/api/lab/board").json(),
                                   "models": client.get("/api/lab/models").json()}))
    js = Path(__file__).parent / "lab_robust_render_test.js"
    out = subprocess.run(["node", str(js), str(fixture)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def test_any_symbol_runs_and_run_all_takes_symbols(client):
    r = client.post("/api/lab/run", json={"model": "05_golden_cross",
                                          "symbols": ["GC=F", "US:AAPL", "BTC-USD"]})
    assert r.status_code == 200, r.text
    runs = r.json()["runs"]
    assert [(x["symbol"], x["instrument"], x["periods_per_year"]) for x in runs] == [
        ("GC=F", "FUT:GC", 252), ("US:AAPL", "US:AAPL", 252), ("BTC-USD", "CRYPTO:BTC-USD", 365)]
    assert {i["name"] for i in r.json()["prov"]["inputs"]} >= {"GC=F trials", "US:AAPL trials"}
    body = client.post("/api/lab/run_all", json={"symbols": ["^GSPC"]}).json()
    assert len(body["ran"]) == 6
    assert {x["symbol"] for x in body["board"]["rows"]} == {"GC=F", "US:AAPL", "BTC-USD", "^GSPC"}
    assert client.post("/api/lab/run_all", json={"symbols": []}).status_code == 422


def test_robustness_takes_the_users_cross_check(client):
    r = client.post("/api/lab/robustness", json={"model": "05_golden_cross", "symbol": "NIFTY",
                                                 "cross": "^GSPC"})
    assert r.status_code == 200, r.text
    res = r.json()["robustness"]
    assert res["cross"]["symbol"] == "^GSPC" and set(res["trials_added"]) == {"NIFTY", "^GSPC"}
    assert set(r.json()["trials"]) == {"NIFTY", "^GSPC"}
    d = client.post("/api/lab/robustness", json={"model": "05_golden_cross", "symbol": "US:AAPL"})
    assert d.json()["robustness"]["cross"]["symbol"] == "^GSPC"
    same = client.post("/api/lab/robustness", json={"model": "05_golden_cross", "symbol": "NIFTY",
                                                    "cross": "NIFTY50"})
    assert same.status_code == 400 and "another instrument" in same.json()["detail"]
    got = client.get("/api/lab/robustness/05_golden_cross/US:AAPL")
    assert got.status_code == 200 and got.json()["robustness"]["instrument"] == "US:AAPL"


def test_instrument_split_and_home_market_endpoints(client, monkeypatch, tmp_path):
    i = client.get("/api/lab/instrument/RELIANCE.NS").json()
    assert (i["id"], i["label"], i["currency"], i["peer_label"]) == (
        "NSE:RELIANCE", "RELIANCE", "INR", "NIFTY")
    assert client.get("/api/lab/instrument/MARS:X").status_code == 400
    sp = client.get("/api/lab/split/NIFTY").json()
    assert sp["instrument"] == "NSE:NIFTY" and sp["build_days"] + sp["test_days"] > 0
    monkeypatch.setattr("shunkan.config.APP_DIR", tmp_path)
    m = client.get("/api/markets").json()
    assert m["home"] == "NSE" and m["defaults"] == ["NIFTY", "BANKNIFTY"]
    assert client.put("/api/markets/home", json={"market": "MARS"}).status_code == 400
    us = client.put("/api/markets/home", json={"market": "US"}).json()
    assert us["home"] == "US" and us["defaults"] == ["^GSPC", "^IXIC"]
    runs = client.post("/api/lab/run", json={"model": "05_golden_cross"}).json()["runs"]
    assert [x["symbol"] for x in runs] == ["^GSPC", "^IXIC"]


def test_instrument_endpoint_says_how_a_bare_symbol_was_read(client):
    i = client.get("/api/lab/instrument/ZZQX").json()
    assert i["id"] == "NSE:ZZQX" and i["market"] == "NSE" and "no market lists" in i["resolved"]
    q = client.get("/api/lab/instrument/US:INFY").json()
    assert q["id"] == "US:INFY" and q["resolved"] is None


def test_curves_carry_what_the_lean_board_drops(client):
    r = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["^GSPC", "NIFTY"]})
    assert r.status_code == 200, r.text
    rows = {x["symbol"]: x for x in client.get("/api/lab/board").json()["board"]["rows"]}
    assert all("regimes" not in x and "periods" not in (x.get("costs") or {}) for x in rows.values())
    for sym in ("^GSPC", "NIFTY"):
        c = client.get(f"/api/lab/curves/{rows[sym]['id']}").json()
        assert c["regimes"]["rows"] and c["costs"]["periods"] and c["costs"]["name"]
        assert c["currency"] == ("USD" if sym == "^GSPC" else "INR")
        assert c["periods_per_year"] == 252 and c["market"] in ("US", "NSE")
        assert "instrument" in c["tradable"]
    us = client.get(f"/api/lab/curves/{rows['^GSPC']['id']}").json()
    assert us["tradable"]["instrument"] == "US:SPY" and us["tradable"]["available"] is True
    assert us["tradable"]["costs"]["name"] and us["tradable_equity"]


def test_presets_are_long_flat_models_with_settings_and_not_seeded(client):
    body = client.get("/api/lab/presets").json()
    _gate(body)
    names = [p["name"] for p in body["presets"]]
    assert names == ["bollinger_breakout", "ema_cross", "macd_trend", "momentum", "rsi_reversion",
                     "sma_cross"]
    for p in body["presets"]:
        assert p["hypothesis"] and p["settings"], p["name"]
        assert not [w for w in p["lint"] if "settings declared" not in w], p["name"]
        assert "NIFTY" not in p["hypothesis"]
    assert len(client.get("/api/lab/models").json()["models"]) == 6
    sma = next(p for p in body["presets"] if p["name"] == "sma_cross")
    assert client.put("/api/lab/models/sma_cross", json={"code": sma["code"]}).status_code == 200
    run = client.post("/api/lab/run", json={"model": "sma_cross", "symbols": ["NIFTY"]})
    assert run.status_code == 200 and run.json()["runs"][0]["model"] == "sma_cross"


def test_presets_match_the_python_presets_long_side():
    from importlib import resources

    from shunkan.backtest import get_strategy
    from shunkan.script import run_script

    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2015-01-01", periods=1500)
    close = pd.Series(1000 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(idx)))), index=idx)
    px = pd.DataFrame({"open": close, "high": close * 1.004, "low": close * 0.996,
                       "close": close, "volume": 1e6})
    for f in resources.files("shunkan.lab").joinpath("examples", "presets").iterdir():
        st = get_strategy(f.name[:-4])
        got = run_script(f.read_text(), px).signal.reindex(idx).fillna(0.0)
        want = st.build_signal(px, **st.defaults).clip(lower=0.0).reindex(idx).fillna(0.0)
        assert (got.iloc[60:] == want.iloc[60:]).all(), f.name


def test_an_ml_fit_is_a_counted_trial(client):
    body = {"symbol": "NIFTY", "period": "5y", "features": ["ret5", "rsi14"]}
    first = client.post("/api/ml/train", json=body).json()
    assert first["trials"]["n"] == 1 and first["test_sharpe"] is not None
    again = client.post("/api/ml/train", json=body).json()
    assert again["trials"]["n"] == 1
    other = client.post("/api/ml/train", json={**body, "horizon": 10}).json()
    assert other["trials"]["n"] == 2
    lab = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["NIFTY"]}).json()
    assert lab["runs"][0]["trials"]["n"] == 3


def test_the_cross_check_step_names_its_symbol(client):
    r = client.post("/api/lab/robustness", json={"model": "06_three_down", "symbol": "^GSPC",
                                                 "cross": "US:AAPL"}).json()["robustness"]
    assert r["funnel"][-1]["step"] == "positive test Sharpe on the cross-check (US:AAPL)"
    got = client.get("/api/lab/robustness/06_three_down/^GSPC").json()["robustness"]
    assert got["funnel"][-1]["step"] == r["funnel"][-1]["step"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_lab_stage3_view_renders_real_results(client, tmp_path):
    assert client.post("/api/lab/run_all", json={"symbols": ["NIFTY", "BANKNIFTY"]}).status_code == 200
    run_us = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["^GSPC"]}).json()
    run_btc = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["BTC-USD"]}).json()
    run_nifty = client.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["NIFTY"]}).json()
    rob = client.post("/api/lab/robustness", json={"model": "05_golden_cross", "symbol": "^GSPC",
                                                   "cross": "NIFTY"})
    assert rob.status_code == 200, rob.text
    fixture = {
        "board": client.get("/api/lab/board").json(), "models": client.get("/api/lab/models").json(),
        "run_us": run_us, "run_btc": run_btc, "run_nifty": run_nifty, "rob": rob.json(),
        "curves_us": client.get(f"/api/lab/curves/{run_us['runs'][0]['id']}").json(),
        "curves_btc": client.get(f"/api/lab/curves/{run_btc['runs'][0]['id']}").json(),
        "audit": client.get("/api/lab/audit/NIFTY").json(),
        "inst": {s: client.get(f"/api/lab/instrument/{s}").json()
                 for s in ("NIFTY", "BANKNIFTY", "^GSPC", "BTC-USD", "US:AAPL")},
    }
    path = tmp_path / "stage3.json"
    path.write_text(json.dumps(fixture))
    js = Path(__file__).parent / "lab_stage3_test.js"
    out = subprocess.run(["node", str(js), str(path)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr


def test_a_chart_look_counts_in_the_bucket_the_lab_reads(monkeypatch):
    from shunkan.lab import Lab

    monkeypatch.setattr(Lab, "_listed", lambda self, iid: iid == "US:AAPL")
    c = TestClient(api.create_app(plugins=[]))
    code = "long_when(close > sma(close, 20))\nexit_when(close < sma(close, 20))\n"
    r = c.post("/api/script/run", json={"symbol": "AAPL", "code": code})
    assert r.status_code == 200 and "US:AAPL" in r.json()["trials"]["source"]
    run = c.post("/api/lab/run", json={"model": "05_golden_cross", "symbols": ["US:AAPL"]}).json()
    assert run["runs"][0]["trials"]["ledger_n"] == 2


def test_lab_panes_merge_into_the_layout_and_never_wipe_it(tmp_path, monkeypatch):
    import shunkan.config as config

    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    c = TestClient(api.create_app(plugins=[]))
    ws = {"widgets": [{"type": "chart", "x": 0, "y": 0, "w": 5, "h": 4}], "channels": {"A": "NIFTY"},
          "models": {"A": "05_golden_cross"}}
    assert c.post("/api/layout?name=main", json=ws).status_code == 200
    lab = {"sizes": {"cl": 300}, "collapsed": {"ledger": True}, "pins": ["NSE:NIFTY"]}
    assert c.post("/api/layout/lab?name=main", json=lab).status_code == 200
    got = c.get("/api/layout?name=main").json()
    assert got["widgets"] == ws["widgets"] and got["models"] == ws["models"] and got["lab"] == lab
    assert c.post("/api/layout?name=main", json={**ws, "channels": {"A": "BANKNIFTY"}}).status_code == 200
    assert c.get("/api/layout?name=main").json()["lab"] == lab
    assert c.post("/api/layout/lab?name=fresh", json=lab).status_code == 200
    assert c.get("/api/layout?name=fresh").json() == {"widgets": None, "lab": lab}
    (tmp_path / "layouts.json").write_text("{not json")
    r = c.post("/api/layout/lab?name=main", json=lab)
    assert r.status_code == 409 and (tmp_path / "layouts.json").read_text() == "{not json"
    assert c.post("/api/layout?name=main", json=ws).status_code == 409
    assert (tmp_path / "layouts.json").read_text() == "{not json"
