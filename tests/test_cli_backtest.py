import io
from datetime import date

from fastapi.testclient import TestClient
from rich.console import Console

from shunkan import cli
from shunkan.backtest import trials as trials_mod
from shunkan.server import create_app


def run(monkeypatch, *argv):
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=300))
    code = cli.main(["backtest", *argv])
    return code, buf.getvalue()


def row(text, label):
    line = next(ln for ln in text.splitlines() if label in ln)
    return line.split(label, 1)[1].strip(" │|")


def test_backtest_prints_the_same_gate_as_validate_mode(monkeypatch):
    code, out = run(monkeypatch, "RELIANCE", "-p", "fast=20", "-p", "slow=100")
    assert code == 0
    with TestClient(create_app()) as c:
        v = c.post("/api/backtest", json={"symbol": "RELIANCE", "strategy": "sma_cross",
                                          "period": "5y", "params": {"fast": 20, "slow": 100},
                                          "mode": "validate"}).json()
    assert row(out, "Trials counted").startswith("1 ")
    assert row(out, "Deflated Sharpe") == f"{v['deflated_sharpe']['dsr']:.3f}"
    assert row(out, "Permutation p") == f"{v['permutation']['p_value']:.3f}"
    gate = "passed" if v["passes"] else "failed"
    assert f"gate: {gate} (not a return forecast)" in out.splitlines()
    assert v["verdict"].split(" [")[0] in " ".join(out.split())


def test_backtest_counts_every_configuration_run_on_the_symbol(monkeypatch):
    led = trials_mod.TrialLedger()
    led.record("RELIANCE", {"other": 1}, 0.4)
    led.record("RELIANCE", {"other": 2}, 0.9)
    monkeypatch.setattr(trials_mod, "TrialLedger", lambda path=None: led)
    code, out = run(monkeypatch, "RELIANCE")
    assert code == 0 and row(out, "Trials counted").startswith("3 ")
    assert led.count("RELIANCE") == 3


def test_no_headline_return_without_the_gate(monkeypatch):
    code, out = run(monkeypatch, "RELIANCE", "--period", "1mo")
    assert code == 1
    assert "Total return" not in out and "need at least" in out


def test_a_restarted_ledger_shows_in_the_backtest_until_acknowledged(monkeypatch, tmp_path):
    from shunkan import config

    path = tmp_path / "trials.json"
    path.write_text("{not json")
    real = trials_mod.TrialLedger
    monkeypatch.setattr(trials_mod, "TrialLedger", lambda p=None: real(path))
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    _, out = run(monkeypatch, "RELIANCE")
    assert f"ledger restarted {date.today().isoformat()}" in row(out, "Trials counted")
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=300))
    assert cli.main(["ack-ledger"]) == 0
    assert "acknowledged" in buf.getvalue() and "ledger restarted" in buf.getvalue()
    _, out = run(monkeypatch, "RELIANCE")
    assert "restarted" not in row(out, "Trials counted")
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=300))
    assert cli.main(["ack-ledger"]) == 0 and "nothing to acknowledge" in buf.getvalue()


def test_offline_lab_run_keeps_nothing_in_the_app_folder(monkeypatch, tmp_path):
    import json

    from shunkan import config

    monkeypatch.setenv("SHUNKAN_OFFLINE", "1")
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=300))
    real = cli._lab_app
    lab = real()
    assert tmp_path / "app" not in lab.root.parents and lab.ledger._path is None
    monkeypatch.setattr(cli, "_lab_app", lambda: lab)
    assert cli.main(["lab", "run", "02_donchian", "US:ZZZQ", "--json"]) == 0
    assert json.loads(lab.runs_path.read_text().splitlines()[-1])["data"]["synthetic"]
    assert not (tmp_path / "app").exists()
    monkeypatch.delenv("SHUNKAN_OFFLINE")
    online = real()
    assert online.root == tmp_path / "app" / "lab" and online.ledger._path == tmp_path / "app" / "trials.json"
