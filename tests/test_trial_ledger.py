import json
import itertools
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import shunkan
from shunkan.backtest import get_strategy
from shunkan.backtest import trials as trials_mod
from shunkan.backtest.trials import TrialLedger, fingerprint, TrialLedgerError
from shunkan.server import create_app


def test_distinct_configs_count_once(tmp_path):
    led = TrialLedger(tmp_path / "trials.json")
    assert led.record("nifty", {"s": "a", "p": 1}, 0.5) == 1
    assert led.record("NIFTY", {"p": 1, "s": "a"}, 0.5) == 1
    assert led.record("NIFTY", {"s": "a", "p": 2}, 1.5) == 2
    assert led.count("RELIANCE") == 0
    assert TrialLedger(tmp_path / "trials.json").count("NIFTY") == 2



def test_record_many_counts_like_record_and_writes_once(tmp_path, monkeypatch):
    led = TrialLedger(tmp_path / "trials.json")
    led.record("NIFTY", {"s": "a"}, 0.5)
    saves = []
    real = led._save
    monkeypatch.setattr(led, "_save", lambda: (saves.append(1), real()))
    items = [({"s": "a"}, 0.5), ({"s": "b"}, None), ({"s": "b"}, 1.0), ({"s": "c", "v": 2.0}, 0.1)]
    assert led.record_many("^NSEI", items) == 3
    assert saves == [1]
    assert led.record_many("NIFTY", [({"s": "c", "v": 2}, 0.1)]) == 3 and saves == [1]
    assert TrialLedger(tmp_path / "trials.json").trials("NIFTY").sharpe_std == 1.0
    assert led.record_many("NIFTY", []) == 3

def test_trials_floor_the_sharpe_spread():
    led = TrialLedger()
    led.record("X", {"a": 1}, 0.50)
    led.record("X", {"a": 2}, 0.51)
    t = led.trials("X")
    assert t.n_trials == 2 and t.sharpe_std == 1.0
    assert "2 configurations run on X" in t.source


def test_empty_symbol_is_one_trial():
    t = TrialLedger().trials("X")
    assert t.n_trials == 1 and t.sharpe_std is None


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"NIFTY": [1]}'])
def test_a_corrupt_ledger_moves_aside_and_every_result_says_so(tmp_path, text):
    path = tmp_path / "trials.json"
    path.write_text(text)
    day = date.today().isoformat()
    led = TrialLedger(path)
    assert led.count("NIFTY") == 0
    aside = tmp_path / f"trials.json.corrupt-{day}"
    assert aside.read_text() == text
    assert led.record("NIFTY", {"a": 1}, 0.5) == 1
    for ledger in (led, TrialLedger(path)):
        src = ledger.trials("NIFTY").source
        assert src.startswith("1 configuration run on NIFTY")
        assert f"ledger restarted {day}" in src and str(aside) in src
    assert f"ledger restarted {day}" in TrialLedger(path).acknowledge()
    assert "restarted" not in led.trials("NIFTY").source
    assert TrialLedger(path).count("NIFTY") == 1 and TrialLedger(path).acknowledge() is None


def test_an_unreadable_ledger_moves_aside(tmp_path):
    path = tmp_path / "trials.json"
    path.mkdir()
    assert TrialLedger(path).trials("NIFTY").n_trials == 1
    assert (tmp_path / f"trials.json.corrupt-{date.today().isoformat()}").is_dir()


def test_a_second_restart_keeps_the_first_file(tmp_path):
    path = tmp_path / "trials.json"
    day = date.today().isoformat()
    for text in ("{one", "{two"):
        path.write_text(text)
        TrialLedger(path).count("NIFTY")
    assert (tmp_path / f"trials.json.corrupt-{day}").read_text() == "{one"
    assert (tmp_path / f"trials.json.corrupt-{day}-2").read_text() == "{two"


def test_a_ledger_that_cannot_move_aside_raises(tmp_path, monkeypatch):
    path = tmp_path / "trials.json"
    path.write_text("{not json")

    def refuse(*a):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "rename", refuse)
    with pytest.raises(TrialLedgerError, match="never reset") as exc:
        TrialLedger(path).count("NIFTY")
    assert str(path) in str(exc.value) and f"mv {path} " in str(exc.value)
    assert path.read_text() == "{not json"


def test_a_restart_note_that_cannot_be_written_never_resets_silently(tmp_path, monkeypatch):
    path = tmp_path / "trials.json"
    path.write_text("{not json")
    real = Path.write_text

    def full(self, *a, **k):
        if self.suffix == ".restarted":
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(TrialLedgerError, match="never reset"):
        TrialLedger(path).count("NIFTY")
    assert path.read_text() == "{not json"
    with pytest.raises(TrialLedgerError):
        TrialLedger(path).trials("NIFTY")
    monkeypatch.setattr(Path, "write_text", real)
    assert "ledger restarted" in TrialLedger(path).trials("NIFTY").source


def test_a_failed_rename_leaves_no_restart_note(tmp_path, monkeypatch):
    path = tmp_path / "trials.json"
    path.write_text("{not json")
    monkeypatch.setattr(Path, "rename", lambda *a: (_ for _ in ()).throw(PermissionError("ro")))
    with pytest.raises(TrialLedgerError):
        TrialLedger(path).count("NIFTY")
    assert not path.with_suffix(".restarted").exists()
    path.with_suffix(".restarted").write_text("ledger restarted 2026-11-20: earlier")
    with pytest.raises(TrialLedgerError):
        TrialLedger(path).count("NIFTY")
    assert path.with_suffix(".restarted").read_text() == "ledger restarted 2026-11-20: earlier"


def test_a_missing_ledger_starts_empty(tmp_path):
    assert TrialLedger(tmp_path / "trials.json").count("NIFTY") == 0


def test_two_ledgers_on_one_path_see_the_union(tmp_path):
    path = tmp_path / "trials.json"
    server, cli = TrialLedger(path), TrialLedger(path)
    server.record("NIFTY", {"a": 1}, 0.5)
    cli.record("NIFTY", {"a": 2}, 0.7)
    cli.record("NIFTY", {"a": 3})
    assert server.count("NIFTY") == 3
    server.record("NIFTY", {"a": 3}, 0.9)
    server.record("NIFTY", {"a": 4}, 1.1)
    assert cli.count("NIFTY") == 4 == TrialLedger(path).count("NIFTY")
    assert cli.trials("NIFTY").sharpe_std == 1.0
    assert TrialLedger(path).trials("NIFTY").n_trials == 4


def test_a_corrupt_ledger_restarts_and_the_endpoints_say_so(tmp_path, monkeypatch):
    path = tmp_path / "trials.json"
    path.write_text("{not json")
    real = trials_mod.TrialLedger
    monkeypatch.setattr(trials_mod, "TrialLedger", lambda p=None: real(path))
    with TestClient(create_app()) as c:
        base = {"symbol": "RELIANCE", "strategy": "sma_cross", "period": "5y"}
        for mode in ("backtest", "validate", "montecarlo"):
            r = c.post("/api/backtest", json={**base, "mode": mode})
            assert r.status_code == 200, mode
            assert f"ledger restarted {date.today().isoformat()}" in r.json()["trials"]["source"]


def test_a_ledger_that_cannot_move_aside_fails_only_the_trial_endpoints(tmp_path, monkeypatch):
    path = tmp_path / "trials.json"
    path.write_text("{not json")
    real = trials_mod.TrialLedger
    monkeypatch.setattr(trials_mod, "TrialLedger", lambda p=None: real(path))

    def refuse(*a):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "rename", refuse)
    with TestClient(create_app()) as c:
        assert c.get("/api/strategies").status_code == 200
        base = {"symbol": "RELIANCE", "strategy": "sma_cross", "period": "5y"}
        for mode in ("backtest", "validate", "montecarlo", "walkforward"):
            r = c.post("/api/backtest", json={**base, "mode": mode})
            assert r.status_code == 503, mode
            assert str(path) in r.json()["detail"] and f"mv {path} " in r.json()["detail"]


@pytest.fixture
def client():
    with TestClient(create_app()) as c:
        yield c


def test_validate_counts_every_run_on_the_symbol(client):
    base = {"symbol": "RELIANCE", "strategy": "sma_cross", "period": "5y"}
    a = client.post("/api/backtest", json={**base, "params": {"fast": 10, "slow": 50}}).json()
    assert a["trials"]["n"] == 1
    client.post("/api/backtest", json={**base, "params": {"fast": 10, "slow": 50}})
    v = client.post("/api/backtest", json={**base, "params": {"fast": 20, "slow": 100},
                                           "mode": "validate"}).json()
    assert v["trials"]["n"] == 2
    assert v["deflated_sharpe"]["expected_max_from_trials"] > 0
    assert "RELIANCE" in v["trials"]["source"]


def test_walkforward_counts_the_combos_it_ran(client):
    from shunkan.backtest.optimize import _degenerate

    strat = get_strategy("sma_cross")
    grid = strat.param_grid
    ran = [c for c in itertools.product(*grid.values())
           if not _degenerate({**strat.defaults, **dict(zip(grid, c))})]
    wf = client.post("/api/backtest", json={"symbol": "TCS", "strategy": "sma_cross",
                                            "period": "10y", "mode": "walkforward"}).json()
    assert wf["trials"]["n"] == len(ran) < len(list(itertools.product(*grid.values())))


def test_failed_walkforward_is_a_400_and_adds_nothing(client):
    r = client.post("/api/backtest", json={"symbol": "HDFCBANK", "strategy": "sma_cross",
                                           "period": "6mo", "mode": "walkforward"})
    assert r.status_code == 400
    ok = client.post("/api/backtest", json={"symbol": "HDFCBANK", "strategy": "sma_cross"})
    assert ok.json()["trials"]["n"] == 1


def test_int_and_float_params_are_one_configuration(client):
    base = {"symbol": "SBIN", "strategy": "bollinger_breakout"}
    client.post("/api/backtest", json=base)
    r = client.post("/api/backtest", json={**base, "params": {"num_std": 2}}).json()
    assert r["trials"]["n"] == 1


def test_swarm_evaluations_count(client):
    d = client.post("/api/swarm", json={"symbol": "ITC", "strategy": "sma_cross",
                                        "particles": 8, "iters": 5}).json()
    best = d["best_params"]
    v = client.post("/api/backtest", json={"symbol": "ITC", "strategy": "sma_cross",
                                           "params": best, "mode": "validate"}).json()
    # n_evals also counts degenerate points (fast >= slow) that were never backtested
    assert 0.9 * d["n_evals"] <= v["trials"]["n"] <= d["n_evals"]


def test_builder_and_script_runs_count(client):
    spec = {"direction": "long",
            "long_entry": [{"left": {"indicator": "RSI", "period": 14}, "op": "<", "value": 35}],
            "long_exit": [{"left": {"indicator": "RSI", "period": 14}, "op": ">", "value": 65}]}
    b = client.post("/api/backtest/build", json={"symbol": "INFY", "period": "5y",
                                                 "spec": spec}).json()
    assert b["trials"]["n"] == 1
    s = client.post("/api/script/run", json={
        "symbol": "INFY", "period": "5y",
        "code": "fast = ema(close, 10)\nslow = ema(close, 40)\nlong_when(cross_above(fast, slow))\n"
                "exit_when(cross_below(fast, slow))"}).json()
    assert s["ok"] and "backtest" in s, s
    assert s["trials"]["n"] == 2


def test_offline_results_say_synthetic(client):
    base = {"symbol": "NIFTY", "strategy": "sma_cross", "period": "2y"}
    for mode in ("backtest", "validate", "montecarlo", "walkforward"):
        r = client.post("/api/backtest", json={**base, "mode": mode,
                                               "period": "10y" if mode == "walkforward" else "2y"}).json()
        assert r["synthetic"] is True, mode
        assert "Synthetic prices" in r["data_note"], mode
    ml = client.post("/api/ml/train", json={"symbol": "NIFTY", "period": "5y",
                                           "features": ["ret5", "rsi14"]})
    assert ml.status_code == 200, ml.text
    assert ml.json()["synthetic"] is True


def test_wrong_parameter_names_are_a_400_not_a_500(client):
    r = client.post("/api/backtest", json={"symbol": "NIFTY", "strategy": "bollinger_breakout",
                                           "params": {"fast": 20}})
    assert r.status_code == 400 and "fast" in r.json()["detail"]
    assert client.post("/api/backtest", json={"symbol": "NIFTY", "strategy": "sma_cross",
                                              "params": {"fast": 20}}).json()["trials"]["n"] == 1


def test_odd_sharpes_still_count_and_undecodable_bytes_restart(tmp_path):
    p = tmp_path / "trials.json"
    p.write_bytes(b"\xff\xfe{}")
    assert TrialLedger(p).count("NIFTY") == 0
    assert "ledger restarted" in TrialLedger(p).trials("NIFTY").source
    p.write_text('{"NIFTY": {"a": "0.5", "b": true, "c": 1.5}}')
    led = TrialLedger(p)
    assert led.count("NIFTY") == 3
    led.record("NIFTY", {"new": 1}, 0.2)
    assert led.trials("NIFTY").n_trials == 4


def test_two_processes_on_one_ledger_lose_no_trial(tmp_path):
    path, ready, go = tmp_path / "trials.json", tmp_path / "ready", tmp_path / "go"
    head = ("import sys, time\nfrom pathlib import Path\n"
            "from shunkan.backtest.trials import TrialLedger\n"
            "def wait(p):\n"
            "    while not Path(p).exists(): time.sleep(0.01)\n"
            f"led = TrialLedger(Path({str(path)!r}))\n")
    first = head + (f"led.record('NIFTY', {{'a': 1}}, 0.1)\nPath({str(ready)!r}).touch()\n"
                    f"wait({str(go)!r})\n"
                    "led.record('NIFTY', {'a': 2}, 0.2)\nled.record('NIFTY', {'a': 3}, 0.3)\n")
    second = head + (f"wait({str(ready)!r})\n"
                     "led.record('NIFTY', {'b': 1}, 0.4)\nled.record('NIFTY', {'b': 2})\n"
                     f"Path({str(go)!r}).touch()\n")
    env = {**os.environ, "PYTHONPATH": str(Path(shunkan.__file__).parents[1])}
    procs = [subprocess.Popen([sys.executable, "-c", src], env=env) for src in (first, second)]
    deadline = time.time() + 60
    for p in procs:
        assert p.wait(timeout=max(deadline - time.time(), 1)) == 0
    assert TrialLedger(path).count("NIFTY") == 5


def test_index_spellings_are_one_bucket(tmp_path):
    led = TrialLedger(tmp_path / "trials.json")
    led.record("NIFTY", {"a": 1}, 0.5)
    assert led.record("^NSEI", {"a": 1}, 0.5) == 1
    led.record("^nsei", {"a": 2}, 0.7)
    led.record("NIFTY50", {"a": 3}, 0.9)
    led.record("^NSEBANK", {"b": 1}, 0.1)
    for s in ("NIFTY", "^NSEI", "NIFTY50", "nifty"):
        assert led.count(s) == 3 and led.trials(s).n_trials == 3
    assert led.count("BANKNIFTY") == 1
    assert "3 configurations run on NIFTY" in led.trials("^NSEI").source
    assert set(json.loads((tmp_path / "trials.json").read_text())) == {"NSE:NIFTY", "NSE:BANKNIFTY"}


def test_old_entries_under_an_alias_still_count(tmp_path):
    p = tmp_path / "trials.json"
    p.write_text(json.dumps({"^NSEI": {"f1": 0.5, "f2": None}, "NIFTY": {"f2": 1.5, "f3": 2.0},
                             "^NSEBANK": {"g1": 0.3}}))
    led = TrialLedger(p)
    assert led.count("NIFTY") == 3 and led.count("^NSEI") == 3
    t = led.trials("NIFTY")
    assert t.n_trials == 3 and t.sharpe_std == pytest.approx(max(1.0, float(
        __import__("numpy").std([0.5, 1.5, 2.0], ddof=1))))
    assert led.count("BANKNIFTY") == 1
    led.record("NIFTY", {"new": 1}, 0.1)
    assert TrialLedger(p).count("^NSEI") == 4
    disk = json.loads(p.read_text())
    assert set(disk["^NSEI"]) == {"f1", "f2"}


def test_new_entries_go_under_the_instrument_id_and_old_keys_keep_counting(tmp_path):
    p = tmp_path / "trials.json"
    p.write_text(json.dumps({"RELIANCE": {"r1": 0.5}, "RELIANCE.NS": {"r2": 0.1, "r1": None},
                             "AAPL": {"a1": 1.0}, "BTC-USD": {"b1": 0.2}}))
    led = TrialLedger(p)
    assert led.count("RELIANCE") == led.count("NSE:RELIANCE") == led.count("RELIANCE.NS") == 2
    assert led.count("US:AAPL") == 1 and led.count("NSE:AAPL") == 1
    assert led.count("CRYPTO:BTC-USD") == led.count("BTC-USD") == 1
    assert led.record("RELIANCE.NS", {"new": 1}, 0.3) == 3
    assert led.record("US:AAPL", {"new": 1}, 0.3) == 2 and led.count("NSE:AAPL") == 1
    disk = json.loads(p.read_text())
    assert disk["NSE:RELIANCE"] == {fingerprint({"new": 1}): 0.3}
    assert disk["RELIANCE"] == {"r1": 0.5} and disk["RELIANCE.NS"] == {"r2": 0.1, "r1": None}
    assert "3 configurations run on RELIANCE" in led.trials("NSE:RELIANCE").source
    assert led.count("INFY") == 0 and led.count("NI FTY") == 0
