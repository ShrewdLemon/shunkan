import ast
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from shunkan.backtest.trials import TrialLedger
from shunkan.lab import Lab, costing
from shunkan.lab import forward as fw
from shunkan.lab.lab import Lab as LabCls
from shunkan.store import HistoryArchive

ALWAYS = "# hypothesis: always long\nlong_when(close > 0)\n"
FLIP = ("# hypothesis: up days follow down days\nd = change(close, 1)\n"
        "long_when(d < 0)\nexit_when(d > 0)\n")
TODAY = pd.Timestamp(date.today())
NOW = TODAY.tz_localize("UTC") + pd.Timedelta(hours=12)


def _frame(start, n, seed=1, walk=True):
    days = pd.bdate_range(start=start, periods=n)
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n))) if walk else np.full(n, 100.0)
    opn = close * (1 + rng.normal(0, 0.002, n))
    return pd.DataFrame({"open": opn, "high": np.maximum(opn, close) * 1.01,
                         "low": np.minimum(opn, close) * 0.99, "close": close,
                         "volume": 1000.0}, index=days)


class Feed:
    history_source = "test-feed"

    def __init__(self, frame):
        self.frame = frame

    def history(self, symbol, period="1y", interval="1d"):
        return self.frame


def _setup(tmp_path, monkeypatch, code=ALWAYS, passes=True):
    from shunkan.markets import rules

    past = _frame(TODAY - pd.Timedelta(days=2200), 1500)
    past = past[[not rules.closed("NSE", d) for d in past.index]]
    past = past[past.index <= TODAY]
    lab = Lab(tmp_path / "lab", Feed(past), TrialLedger(tmp_path / "trials.json"),
              HistoryArchive(tmp_path / "store"))
    lab.save("m", code)
    run = lab.run("m", symbols=("NIFTY",), split=str(past.index[800].date()))[0]
    orig = LabCls._judge

    def judge(self, r, t, tinfo, periods=252):
        now, f = orig(self, r, t, tinfo, periods)
        return {**now, "passes": passes, "verdict": "PASS (test)" if passes else now["verdict"]}, f

    monkeypatch.setattr(LabCls, "_judge", judge)
    box = {"px": past}
    f = fw.Forward(lab, tmp_path / "forward", bars=lambda meta: box["px"], clock=lambda: NOW)
    return lab, f, run, box


def _extend(box, n, seed=7):
    nxt = _frame(TODAY + pd.Timedelta(days=1), n, seed=seed)
    box["px"] = pd.concat([box["px"], nxt])
    return nxt


def test_failed_or_edited_run_refused(tmp_path, monkeypatch):
    lab, f, run, _ = _setup(tmp_path, monkeypatch, passes=False)
    with pytest.raises(fw.NotPromotable, match="does not pass"):
        f.promote(run["id"])
    monkeypatch.setattr(LabCls, "_judge", lambda self, r, t, i, p=252: ({"passes": True}, None))
    lab.save("m", ALWAYS + "# edited\n")
    with pytest.raises(fw.NotPromotable, match="edited after this run"):
        f.promote(run["id"])
    assert not (tmp_path / "forward").exists() or not any((tmp_path / "forward").iterdir())


def test_promote_freezes_fingerprint_and_refuses_twice(tmp_path, monkeypatch):
    lab, f, run, _ = _setup(tmp_path, monkeypatch)
    out = f.promote(run["id"])
    fp = out["fingerprint"]
    assert fp["instrument"] == "NSE:NIFTY" and fp["bars"] == "1d" and fp["run_id"] == run["id"]
    assert fp["code_sha256"] == run["code_sha256"] and fp["cost_table"]["id"]
    assert out["forward_after"] == str(TODAY.date()) and out["expectation"]["reproduced"]
    assert out["status"] == "active" and "20-session look" in out["verdict"]
    with pytest.raises(fw.NotPromotable, match="already forward-running"):
        f.promote(run["id"])
    lab.save("m", ALWAYS + "# edited after promotion\n")
    s = f.show(out["id"])
    assert s["model_edited_since"] and s["status"] == "active"


def test_daily_signal_fills_at_next_open_with_dated_cost(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    nxt = _extend(box, 3)
    res = f.run_due()
    assert res["runs"][0]["added"] > 0
    rows = f._ledger(f._meta(fid)).rows()
    fills = [r for r in rows if r["type"] == "fill"]
    assert len(fills) == 1
    d0 = nxt.index[0]
    fill = fills[0]
    assert fill["bar"] == str(d0.date()) and fill["at"] == "open"
    o = float(nxt["open"].iloc[0])
    model = costing.model_for(lab.instrument("NIFTY"), "market")
    buy = costing.day_rates(model, d0, o)["buy_bps"] / 1e4
    cap = costing.CAPITAL
    assert fill["price"] == pytest.approx(o)
    assert fill["qty"] == int(cap // (o * (1 + buy)))
    assert fill["cost_bps"] == pytest.approx(buy * 1e4)
    marks = [r for r in rows if r["type"] == "mark"]
    assert [m["bar"] for m in marks] == [str(d.date()) for d in nxt.index]
    c = float(nxt["close"].iloc[-1])
    assert marks[-1]["equity"] == pytest.approx(cap - fill["qty"] * o * (1 + buy) + fill["qty"] * c)
    assert f.run_due()["runs"][0]["added"] == 0


def test_ledger_append_only_and_pre_promotion_bars_refused(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    led = f._ledger(f._meta(fid))
    with pytest.raises(fw.LedgerError, match="not after promotion"):
        led.append([{"type": "mark", "bar": str(TODAY.date()), "equity": 1.0, "pnl": 0.0}])
    _extend(box, 2)
    f.run_due()
    last = led.rows()[-1]["bar"]
    with pytest.raises(fw.LedgerError, match="already marked"):
        led.append([{"type": "mark", "bar": last, "equity": 1.0, "pnl": 0.0}])
    p = tmp_path / "forward" / fid / "ledger.jsonl"
    lines = p.read_text().splitlines()
    row = json.loads(lines[1])
    row["qty"] = 999
    lines[1] = json.dumps(row, separators=(",", ":"))
    p.write_text("\n".join(lines) + "\n")
    with pytest.raises(fw.LedgerError, match="chain broken"):
        led.rows()
    assert f.show(fid)["status"] == "ledger broken"
    assert "error" in f.run_due()["runs"][0]


def test_bars_before_promotion_never_traded(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    f.run_due()
    assert [r["type"] for r in f._ledger(f._meta(fid)).rows()] == ["promoted"]


def test_verdict_only_at_looks(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch, code=FLIP)
    fid = f.promote(run["id"])["id"]
    _extend(box, 19)
    f.run_due()
    s = f.show(fid)
    assert s["stats"]["sessions"] == 19 and s["alarm"] is None
    assert "no verdict until the 20-session look (19 of 20" in s["verdict"]
    assert all(L["status"] == "pending" for L in s["looks"])
    box["px"] = pd.concat([box["px"], _frame(box["px"].index[-1] + pd.Timedelta(days=1), 5, 9)])
    f.run_due()
    s = f.show(fid)
    looks = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "look"]
    assert [r["look"] for r in looks] == [20]
    assert looks[0]["stats"]["sessions"] == 20 and s["stats"]["sessions"] == 24
    assert s["looks"][0]["status"] == "written" and s["verdict"] == looks[0]["verdict"]
    f.run_due()
    assert len([r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "look"]) == 1


def test_band_reads():
    bt = list(np.random.default_rng(0).normal(0.01, 0.02, 50))
    inside = fw.band(bt, [0.01, 0.012, 0.008])
    assert inside["inside"] and fw._verdict(inside, 20)[1] is False
    below = fw.band(bt, [-0.2, -0.2, -0.2])
    assert below["side"] == "below" and "decay alarm" in fw._verdict(below, 20)[0]
    assert fw.band(bt, [])["inside"] is None and fw.band(bt[:3], [0.1])["inside"] is None


def test_risk_refusal_is_a_row(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"], limits={"max_order_qty": 1})["id"]
    _extend(box, 2)
    f.run_due()
    rows = f._ledger(f._meta(fid)).rows()
    orders = [r for r in rows if r["type"] == "order"]
    assert orders and not any(r["allowed"] for r in orders)
    assert {r["reason"] for r in orders} == {"ORDER_SIZE"}
    assert not [r for r in rows if r["type"] == "fill"]
    assert f.show(fid)["risk"]["refusals"] == {"ORDER_SIZE": len(orders)}
    with pytest.raises(fw.NotPromotable, match="no 'unlimited'"):
        fw._limits(1e6, 100.0, {"max_drawdown": 0})


def test_routes(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from shunkan.server import routes_forward

    lab, f, run, box = _setup(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(routes_forward.build(lambda: lab, make=lambda _: f))
    c = TestClient(app)
    assert c.post("/api/forward/promote", json={"run_id": "nope"}).status_code == 404
    r = c.post("/api/forward/promote", json={"run_id": run["id"]})
    assert r.status_code == 200, r.text
    fid = r.json()["id"]
    assert c.get("/api/forward").json()["runs"][0]["id"] == fid
    assert c.get(f"/api/forward/{fid}").json()["status"] == "active"
    assert c.get("/api/forward/20200101T000000-deadbeef").status_code == 404
    assert c.post("/api/forward/run-due").status_code == 200
    assert c.post("/api/forward/promote", json={"run_id": run["id"]}).status_code == 422


def test_no_order_placing_imports():
    banned_modules = {"shunkan.data.brokers", "kiteconnect", "httpx", "requests",
                      "shunkan.algo.paper", "shunkan.stream.ticker"}
    banned_attrs = {"place_order", "modify_order", "cancel_order", "place_gtt_order"}
    root = Path(__file__).resolve().parents[1] / "src" / "shunkan"
    for rel in ("lab/forward.py", "server/routes_forward.py"):
        tree = ast.parse((root / rel).read_text())
        imports, attrs = set(), set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                imports.update(a.name for a in n.names)
            elif isinstance(n, ast.ImportFrom):
                imports.add(n.module or "")
            elif isinstance(n, ast.Attribute):
                attrs.add(n.attr)
        assert not {i for i in imports if any(i.startswith(b) for b in banned_modules)}, rel
        assert not (attrs & banned_attrs), rel
