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
        self.frame, self.calls = frame, 0

    def history(self, symbol, period="1y", interval="1d"):
        self.calls += 1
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
    f = fw.Forward(lab, tmp_path / "forward", bars=lambda meta: box["px"], clock=lambda: _after(box))
    return lab, f, run, box


def _after(box):
    """NOW, or just past the last bar's NSE close once the bars run beyond it."""
    return max(NOW, box["px"].index[-1].tz_localize("UTC") + pd.Timedelta(hours=11))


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


def test_daily_run_that_dropped_intraday_rules_is_not_promotable(tmp_path, monkeypatch):
    real = LabCls.__dict__["bars_for"]
    monkeypatch.setattr(LabCls, "bars_for", staticmethod(lambda name, code, bars: "1d"))
    lab, f, run, _ = _setup(tmp_path, monkeypatch, code=ALWAYS + "# stop: 1\n")
    monkeypatch.setattr(LabCls, "bars_for", real)
    with pytest.raises(fw.NotPromotable, match=r"dropped the model's own rules.*'# stop:'"):
        f.promote(run["id"])


def test_concurrent_promotions_of_one_run_make_one_forward_run(tmp_path, monkeypatch):
    import threading
    import time

    lab, f, run, box = _setup(tmp_path, monkeypatch)
    orig = fw.Forward._expectation

    def slow(self, *a, **k):
        time.sleep(0.3)
        return orig(self, *a, **k)

    monkeypatch.setattr(fw.Forward, "_expectation", slow)
    res = []

    def go():
        try:
            res.append(f.promote(run["id"])["id"])
        except fw.NotPromotable as exc:
            res.append(str(exc))

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(f._metas()) == 1
    assert sum("already forward-running" in r for r in res) == 1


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
    cap = costing.CAPITAL
    assert fill["price"] == pytest.approx(o)
    assert fill["qty"] == fw._units(cap, o, model, d0, 0)
    buy = fw._rates(model, d0, o, fill["qty"] * o)[0]
    assert fill["qty"] * o * (1 + buy) <= cap < (fill["qty"] + 1) * o * (1 + buy)
    assert fill["cost_bps"] == pytest.approx(buy * 1e4)
    marks = [r for r in rows if r["type"] == "mark"]
    assert [m["bar"] for m in marks] == [str(d.date()) for d in nxt.index]
    c = float(nxt["close"].iloc[-1])
    assert marks[-1]["equity"] == pytest.approx(cap - fill["qty"] * o * (1 + buy) + fill["qty"] * c)
    assert f.run_due()["runs"][0]["added"] == 0


def test_daily_bar_marked_only_once_its_session_is_over(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    nxt = _extend(box, 2)
    d1 = nxt.index[-1]
    final = box["px"].copy()
    partial = final.copy()
    partial.loc[d1, "close"] = float(partial.loc[d1, "open"]) * 0.97
    box["px"] = partial
    f._clock = lambda: pd.Timestamp(f"{d1.date()} 11:00", tz=IST).tz_convert("UTC")
    res = f.run_due()["runs"][0]
    assert "not complete" in res["note"]
    marks = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"]
    assert [m["bar"] for m in marks] == [str(nxt.index[0].date())]
    box["px"] = final
    f._clock = lambda: pd.Timestamp(f"{d1.date()} 16:05", tz=IST).tz_convert("UTC")
    assert "note" not in f.run_due()["runs"][0]
    m = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-1]
    assert m["bar"] == str(d1.date()) and m["close"] == pytest.approx(float(final.loc[d1, "close"]))


def test_fixed_fees_charged_on_the_order_not_the_cost_tables_capital(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"], capital=10_000.0)["id"]
    nxt = _extend(box, 2)
    f.run_due()
    fill = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "fill"][0]
    model = costing.model_for(lab.instrument("NIFTY"), "market")
    assert model.settings["capital"] == costing.CAPITAL and model.settings["brokerage"] == 20.0
    notional = fill["qty"] * fill["price"]
    parts = costing.day_rates(model, nxt.index[0], fill["price"])["parts"]
    variable = sum(b for k, (b, _) in parts.items() if k not in ("brokerage", "gst")) / 1e4
    assert fill["cost"] - notional * variable >= 20.0
    assert fill["cost_bps"] > 20.0 and notional + fill["cost"] <= 10_000.0


def _live(tmp_path, monkeypatch, stored, at):
    """A daily forward run on the app's own price path (Lab.history, no bars=
    override), every clock (store captures included) set by the test; the
    store's 5-day age gate is lifted so only the forward's freshness rule acts."""
    from shunkan.lab import lab as lab_mod
    from shunkan.store import store as store_mod

    clock = {"t": at}
    monkeypatch.setattr(lab_mod, "STALE_DAYS", 100_000)
    monkeypatch.setattr(store_mod, "_now_utc", lambda: clock["t"].to_pydatetime())
    feed = Feed(stored)
    lab = Lab(tmp_path / "lab", feed, TrialLedger(tmp_path / "trials.json"),
              HistoryArchive(tmp_path / "store"))
    lab.save("m", ALWAYS)
    run = lab.run("m", symbols=("NIFTY",), split=str(stored.index[800].date()))[0]
    orig = LabCls._judge
    monkeypatch.setattr(LabCls, "_judge", lambda self, r, t, i, p=252: (
        {**orig(self, r, t, i, p)[0], "passes": True, "verdict": "PASS (test)"}, None))
    f = fw.Forward(lab, tmp_path / "forward", clock=lambda: clock["t"])
    return lab, f, f.promote(run["id"])["id"], feed, clock


def _sessions_to(last_before):
    from shunkan.markets import rules

    days = _frame(last_before - pd.Timedelta(days=2300), 1700)
    days = days[[not rules.closed("NSE", d) for d in days.index] & (days.index <= last_before)]
    return days, fw.intraday.session_end("NSE", days.index[-1]) + pd.Timedelta(minutes=fw.GRACE_MIN)


def test_daily_run_due_refreshes_a_store_captured_before_the_last_session(tmp_path, monkeypatch):
    allb, done = _sessions_to(TODAY - pd.Timedelta(days=10))
    stored = allb.iloc[:-3]
    lab, f, fid, feed, clock = _live(tmp_path, monkeypatch, stored,
                                     stored.index[-1].tz_localize("UTC") + pd.Timedelta(hours=14))
    feed.frame, clock["t"] = allb, done + pd.Timedelta(hours=3)
    res = f.run_due()["runs"][0]
    assert res["added"] > 0 and "note" not in res
    marks = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"]
    assert [m["bar"] for m in marks] == [str(d.date()) for d in allb.index[-3:]]
    n = feed.calls
    assert f.run_due()["runs"][0] == {**res, "added": 0, "looks_written": []} and feed.calls == n


def test_daily_refresh_failure_says_the_bars_may_be_stale(tmp_path, monkeypatch):
    allb, done = _sessions_to(TODAY - pd.Timedelta(days=10))
    stored = allb.iloc[:-3]
    lab, f, fid, feed, clock = _live(tmp_path, monkeypatch, stored,
                                     stored.index[-1].tz_localize("UTC") + pd.Timedelta(hours=14))

    def down(*a, **k):
        raise OSError("source down")

    feed.history, clock["t"] = down, done + pd.Timedelta(hours=3)
    res = f.run_due()["runs"][0]
    assert res["added"] == 0 and "bars may be stale" in res["note"] and "source down" in res["note"]


def test_daily_partial_bar_captured_mid_session_is_refreshed_before_marking(tmp_path, monkeypatch):
    allb, done = _sessions_to(TODAY - pd.Timedelta(days=10))
    d = allb.index[-1]
    lab, f, fid, feed, clock = _live(tmp_path, monkeypatch, allb.iloc[:-1],
                                     allb.index[-2].tz_localize("UTC") + pd.Timedelta(hours=14))
    partial = allb.iloc[-1:].copy()
    partial["close"] = float(partial["open"].iloc[0]) * 0.97
    clock["t"] = pd.Timestamp(f"{d.date()} 11:00", tz=IST).tz_convert("UTC")
    lab.archive.upsert("NSE:NIFTY", partial, "test-feed")
    feed.frame, clock["t"] = allb, done + pd.Timedelta(hours=3)
    f.run_due()
    m = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-1]
    assert m["bar"] == str(d.date()) and m["close"] == pytest.approx(float(allb["close"].iloc[-1]))


def test_daily_store_missing_the_last_session_asks_again_at_most_every_grace(tmp_path, monkeypatch):
    allb, done = _sessions_to(TODAY - pd.Timedelta(days=10))
    lab, f, fid, feed, clock = _live(tmp_path, monkeypatch, allb.iloc[:-1],
                                     allb.index[-2].tz_localize("UTC") + pd.Timedelta(hours=14))
    clock["t"] = done + pd.Timedelta(minutes=5)
    lab.archive.upsert("NSE:NIFTY", allb.iloc[-6:-1], "test-feed")
    clock["t"] = done + pd.Timedelta(minutes=15)
    n = feed.calls
    res = f.run_due()["runs"][0]
    assert res["added"] == 0 and f"no bar for {allb.index[-1].date()}" in res["note"]
    assert feed.calls == n
    feed.frame, clock["t"] = allb, done + pd.Timedelta(minutes=5 + fw.GRACE_MIN + 1)
    res = f.run_due()["runs"][0]
    assert feed.calls == n + 1 and res["added"] > 0 and "note" not in res
    assert [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-1]["bar"] == \
        str(allb.index[-1].date())


def _restate(box, n, f, seed=8):
    """n more bars continuing the last close, then every bar before them
    restated x f, as an adjusted source does after a split or dividend."""
    last = box["px"].index[-1]
    more = _frame(last + pd.Timedelta(days=1), n, seed=seed)
    more[["open", "high", "low", "close"]] *= float(box["px"]["close"].iloc[-1]) / float(more["open"].iloc[0])
    old = box["px"].copy()
    old[["open", "high", "low", "close"]] *= f
    box["px"] = pd.concat([old, more])
    return more


def test_split_or_bonus_scales_units_not_equity(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    _extend(box, 3)
    f.run_due()
    before = f.show(fid)["stats"]
    q = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-1]["qty"]
    more = _restate(box, 3, 0.5)
    more[["open", "high", "low", "close"]] *= 0.5
    box["px"].loc[more.index] = more
    assert "error" not in f.run_due()["runs"][0]
    rows = f._ledger(f._meta(fid)).rows()
    adj = [r for r in rows if r["type"] == "adjust"]
    assert len(adj) == 1 and adj[0]["kind"] == "split" and adj[0]["split"] == "2:1"
    assert adj[0]["qty_after"] == 2 * q and adj[0]["cash"] == 0.0
    s = f.show(fid)
    assert s["status"] == "active" and s["risk"]["tripped"] is None
    assert abs(s["stats"]["pnl_pct"] - before["pnl_pct"]) < 0.06
    assert [r["qty"] for r in rows if r["type"] == "mark"][-1] == 2 * q
    f.run_due()
    assert len([r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "adjust"]) == 1
    assert fw._ratio(1 / 0.5) == (2, 1) and fw._ratio(1 / 10) == (1, 10) and fw._ratio(1.1) == (11, 10)
    assert fw._ratio(1 / 0.98) is None and fw._ratio(1 / 0.73) is None


def test_dividend_restatement_credited_as_cash(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    _extend(box, 3)
    f.run_due()
    m = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-1]
    _restate(box, 2, 0.98)
    f.run_due()
    adj = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "adjust"]
    assert len(adj) == 1 and adj[0]["kind"] == "dividend" and adj[0]["qty_after"] == m["qty"]
    assert adj[0]["cash"] == pytest.approx(m["qty"] * m["close"] * 0.02)
    assert "inferred" in adj[0]["why"]
    nxt = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-2]
    assert nxt["cash"] == pytest.approx(m["cash"] + adj[0]["cash"])


def test_overlapping_run_dues_book_one_restatement_once(tmp_path, monkeypatch):
    import threading
    import time

    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    _extend(box, 3)
    f.run_due()
    m = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"][-1]
    px = box["px"].copy()
    px[["open", "high", "low", "close"]] *= 0.98
    box["px"] = px

    def slow(meta):
        time.sleep(0.3)
        return box["px"]

    f._bars_fn = slow
    out = []
    ts = [threading.Thread(target=lambda: out.append(f.run_due())) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(o["runs"][0]["added"] for o in out) == [0, 1]
    adj = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "adjust"]
    assert len(adj) == 1 and adj[0]["cash"] == pytest.approx(m["qty"] * m["close"] * 0.02)


def test_unexplained_restatement_stops_the_run(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch)
    fid = f.promote(run["id"])["id"]
    _extend(box, 3)
    f.run_due()
    n = len(f._ledger(f._meta(fid)).rows())
    _restate(box, 2, 0.73)
    res = f.run_due()["runs"][0]
    assert "not a clean split ratio nor a dividend" in res["error"]
    assert len(f._ledger(f._meta(fid)).rows()) == n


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


def test_ledger_tail_edit_or_drop_detected(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch, code=FLIP)
    fid = f.promote(run["id"])["id"]
    _extend(box, 20)
    f.run_due()
    p = tmp_path / "forward" / fid / "ledger.jsonl"
    good = p.read_text()
    lines = good.splitlines()
    last = json.loads(lines[-1])
    assert last["type"] == "look"
    last["verdict"] = "inside the band (EDITED)"
    p.write_text("\n".join(lines[:-1] + [json.dumps(last, separators=(",", ":"))]) + "\n")
    s = f.show(fid)
    assert s["status"] == "ledger broken" and "the last, was edited" in s["ledger_error"]
    assert "error" in f.run_due()["runs"][0]
    p.write_text("\n".join(lines[:-1]) + "\n")
    assert "dropped from or added to its end" in f.show(fid)["ledger_error"]
    p.write_text(good)
    assert f.show(fid)["status"] == "active"
    (tmp_path / "forward" / fid / "ledger.head").unlink()
    assert "no head" in f.show(fid)["ledger_error"]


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


def test_band_series_is_continuous_and_matches_band_at_whole_counts():
    bt = list(np.random.default_rng(0).normal(0.01, 0.02, 50))
    b = fw.band_series(bt, 0.5, 120)
    assert b["sessions"] == list(range(121)) and b["expected_trades"][40] == pytest.approx(20.0)
    assert b["p5"][0] == b["p50"][0] == b["p95"][0] == 0.0
    assert all(lo <= mid <= hi for lo, mid, hi in zip(b["p5"], b["p50"], b["p95"]))
    w = np.subtract(b["p95"], b["p5"])
    assert (np.diff(w[1:]) > 0).all()
    one = fw.band(bt, [0.0] * 20)
    for k in ("p5", "p50", "p95"):
        assert b[k][40] == pytest.approx(one[k], abs=0.02)
    assert b["p50"][41] == pytest.approx((b["p50"][40] + b["p50"][42]) / 2, abs=0.01)
    assert fw.band_series(bt[:3], 0.5, 120)["reason"] and fw.band_series(bt, None, 120)["p5"] == []


def test_show_draws_band_and_path_without_touching_looks(tmp_path, monkeypatch):
    lab, f, run, box = _setup(tmp_path, monkeypatch, code=FLIP)
    fid = f.promote(run["id"])["id"]
    _extend(box, 25)
    f.run_due()
    looks = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "look"]
    s = f.show(fid)
    e, b = s["expectation"], s["band_series"]
    assert b["sessions"][-1] == 120 and b["trades_per_session"] == pytest.approx(e["trades"] / e["test_sessions"])
    pts = s["forward_series"]["points"]
    assert len(pts) == s["stats"]["sessions"] == 25 and [p["n"] for p in pts] == list(range(1, 26))
    assert pts[-1]["pnl"] == pytest.approx(s["stats"]["pnl"])
    assert pts[19]["closed_return"] == pytest.approx(looks[0]["band"]["forward"])
    assert pts[19]["closed_trades"] == looks[0]["band"]["k"]
    assert [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "look"] == looks
    assert s["looks"][0]["band"] == looks[0]["band"] and s["verdict"] == looks[0]["verdict"]
    assert "band_series" not in f.list()[0]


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


IST = "Asia/Kolkata"


def _minutes(days, seed, drift=8e-5, sd=3e-4, start=20000.0):
    """NSE index minutes 09:15-15:29 with a planted drift 10:00-10:59 (as in test_intraday)."""
    rng = np.random.default_rng(seed)
    mins = np.arange(9 * 60 + 15, 15 * 60 + 30)
    r = rng.normal(0.0, sd, (len(days), len(mins)))
    r[:, (mins >= 600) & (mins < 660)] += drift
    close = start * np.exp(np.cumsum(r.ravel()))
    open_ = np.r_[start, close[:-1]]
    t = [pd.Timestamp(d) + pd.Timedelta(minutes=int(m)) for d in days for m in mins]
    return pd.DataFrame({"time": t, "open": open_, "high": np.maximum(open_, close) * 1.00002,
                         "low": np.minimum(open_, close) * 0.99998, "close": close, "volume": 0,
                         "oi": 0})


def _store(tmp_path, df):
    p = tmp_path / "store" / "ext" / "upstox" / "index_1m"
    p.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p / "NIFTY.parquet")


def _intraday(tmp_path, code=None, n_fwd=25):
    from shunkan.data.provider import SyntheticProvider
    from shunkan.lab import intraday
    from shunkan.markets import rules

    past_days = rules.sessions("NSE", "2024-08-01", "2025-03-31")
    fwd_days = rules.sessions("NSE", "2025-04-01", "2025-07-31")[:n_fwd]
    past = _minutes(past_days, 3)
    _store(tmp_path, past)
    lab = Lab(tmp_path / "lab", SyntheticProvider(), TrialLedger(tmp_path / "trials.json"),
              HistoryArchive(tmp_path / "store"))
    lab.save("intraday_hour", code or intraday.EXAMPLES["intraday_hour"])
    run = intraday.run(lab, "intraday_hour", "NIFTY", "2025-01-01", costs="flat")
    fwd = _minutes(fwd_days, 11, start=float(past["close"].iloc[-1]))
    pre = pd.DataFrame({"time": [pd.Timestamp(fwd_days[1]) + pd.Timedelta(hours=9)], "open": 1.0,
                        "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0, "oi": 0})
    clock = {"now": pd.Timestamp(f"{fwd_days[0].date()} 09:30", tz=IST).tz_convert("UTC")}
    f = fw.Forward(lab, tmp_path / "forward", clock=lambda: clock["now"])
    return lab, f, run, clock, fwd_days, pd.concat([past, fwd, pre], ignore_index=True)


def _ist(day, hm):
    return pd.Timestamp(f"{pd.Timestamp(day).date()} {hm}", tz=IST).tz_convert("UTC")


def test_intraday_pass_promotes_and_trades_forward_sessions(tmp_path):
    lab, f, run, clock, days, full = _intraday(tmp_path)
    assert run["passes"], run["verdict"]
    assert run["bars"] == "1m" and run["test_sessions"] > 0 and run["last_close"] > 0
    assert len(run["trade_returns"]) == run["trades_n"]
    out = f.promote(run["id"])
    assert out["bars"] == "1m" and out["fingerprint"]["bars"] == "1m"
    assert out["forward_after"] == clock["now"].isoformat()
    assert out["expectation"]["trade_returns"] == pytest.approx(run["trade_returns"])
    assert out["periods_per_year"] == 252 and out["status"] == "active"
    fid = out["id"]

    _store(tmp_path, full)
    clock["now"] = _ist(days[2], "12:00")
    res = f.run_due()["runs"][0]
    assert "not complete" in res["note"], res
    rows = f._ledger(f._meta(fid)).rows()
    after = pd.Timestamp(out["forward_after"])
    assert all(pd.Timestamp(r["bar"]) > after for r in rows if "bar" in r)
    fills = [r for r in rows if r["type"] == "fill"]
    marks = [r for r in rows if r["type"] == "mark"]
    assert [m["bar"] for m in marks] == [_ist(d, "15:29").isoformat() for d in days[:2]]
    assert all(m["qty"] == 0 and "Upstox" in m["source"] for m in marks)
    assert len(fills) == 4
    e, x = fills[0], fills[1]
    assert e["bar"] == _ist(days[0], "10:00").isoformat() and e["side"] == "BUY"
    assert x["bar"] == _ist(days[0], "11:00").isoformat() and x["why"] == "flat_after"
    assert x["at"] == "open" and x["qty_after"] == 0 and e["cost_bps"] == pytest.approx(10.0)
    t = full.assign(time=pd.to_datetime(full["time"]).dt.tz_localize(IST).dt.tz_convert("UTC"))
    t = t.set_index("time")
    o_in, o_out = float(t.loc[_ist(days[0], "10:00"), "open"]), float(t.loc[_ist(days[0], "11:00"), "open"])
    assert e["price"] == pytest.approx(o_in) and x["price"] == pytest.approx(o_out)
    assert e["qty"] == int(costing.CAPITAL // (o_in * 1.001))
    assert x["trade_return"] == pytest.approx(o_out * 0.999 / (o_in * 1.001) - 1)
    assert f.run_due()["runs"][0]["added"] == 0

    clock["now"] = _ist(days[-1], "17:00")
    f.run_due()
    s = f.show(fid)
    assert s["stats"]["sessions"] == len(days) and s["stats"]["trades"] == len(days)
    assert s["looks"][0]["status"] == "written" and s["looks"][0]["band"]["k"] == 20
    assert s["risk"]["orders_checked"] == len(days) and s["risk"]["refused"] == 0


def test_intraday_forward_bars_contract(tmp_path):
    from shunkan.lab import intraday

    lab, f, run, clock, days, full = _intraday(tmp_path, n_fwd=3)
    _store(tmp_path, full)
    since = clock["now"]
    b = intraday.forward_bars("NSE:NIFTY", since, lab=lab)
    assert str(b.index.tz) == "UTC" and (b.index > since).all()
    local = b.index.tz_convert(IST)
    mod = local.hour * 60 + local.minute
    assert ((mod >= 555) & (mod < 930)).all() and len(b) == 3 * 375 - 16
    assert b["source"].str.contains("Upstox index 1-minute").all()
    w = intraday.forward_bars("NSE:NIFTY", since, lab=lab, warmup_sessions=2)
    assert len(w) == len(b) + 16 + 375 and (w.index <= since).sum() == 16 + 375


def test_intraday_overnight_refused_plainly(tmp_path):
    from shunkan.lab import intraday

    code = intraday.EXAMPLES["intraday_hour"].replace("# bars: 1m\n", "# bars: 1m\n# overnight: yes\n")
    lab, f, run, *_ = _intraday(tmp_path, code=code, n_fwd=2)
    with pytest.raises(fw.NotPromotable, match="overnight"):
        f.promote(run["id"])


def test_intraday_session_with_bars_ending_early_waits_and_never_wedges(tmp_path):
    lab, f, run, clock, days, full = _intraday(tmp_path, n_fwd=4)
    fid = f.promote(run["id"])["id"]
    t = pd.to_datetime(full["time"])
    cut = (t.dt.normalize() == pd.Timestamp(days[1].date())) & (t > pd.Timestamp(f"{days[1].date()} 12:00"))
    upto = t < pd.Timestamp(days[2].date())
    _store(tmp_path, full[upto & ~cut])
    clock["now"] = _ist(days[1], "16:30")
    res = f.run_due()["runs"][0]
    assert f"session {days[1].date()} not complete" in res["note"]
    assert f.show(fid)["stats"]["sessions"] == 1
    _store(tmp_path, full)
    clock["now"] = _ist(days[3], "17:00")
    for _ in range(2):
        assert "error" not in f.run_due()["runs"][0]
    s = f.show(fid)
    assert s["stats"]["sessions"] == 4 and s["status"] == "active"
    marks = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"]
    assert marks[1]["bar"] == _ist(days[1], "15:29").isoformat()
    assert not any("bars_end_early" in m for m in marks)


def test_intraday_session_ending_early_is_traded_once_a_later_one_exists(tmp_path):
    lab, f, run, clock, days, full = _intraday(tmp_path, n_fwd=3)
    fid = f.promote(run["id"])["id"]
    t = pd.to_datetime(full["time"])
    cut = (t.dt.normalize() == pd.Timestamp(days[1].date())) & (t > pd.Timestamp(f"{days[1].date()} 12:00"))
    _store(tmp_path, full[~cut])
    clock["now"] = _ist(days[2], "17:00")
    f.run_due()
    marks = [r for r in f._ledger(f._meta(fid)).rows() if r["type"] == "mark"]
    assert [m["bar"] for m in marks] == [_ist(days[0], "15:29").isoformat(),
                                        _ist(days[1], "12:00").isoformat(),
                                        _ist(days[2], "15:29").isoformat()]
    assert "bars_end_early" in marks[1] and "bars_end_early" not in marks[2]
    _store(tmp_path, full)
    assert f.run_due()["runs"][0]["added"] == 0
