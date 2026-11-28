import numpy as np
import pandas as pd
import pytest

from shunkan.backtest.trials import TrialLedger
from shunkan.data.provider import SyntheticProvider
from shunkan.lab import Lab, intraday
from shunkan.markets import resolve, rules
from shunkan.store import HistoryArchive

HOUR = intraday.EXAMPLES["intraday_hour"]


def _lab(tmp_path):
    return Lab(tmp_path / "lab", SyntheticProvider(), TrialLedger(tmp_path / "trials.json"),
               HistoryArchive(tmp_path / "store"))


def _write_index(store, code, days, seed=3, drift=8e-5, sd=3e-4, shuffle=False, extra=None):
    """Synthetic NSE index minutes 09:15-15:29 with a planted drift 10:00-10:59."""
    rng = np.random.default_rng(seed)
    mins = np.arange(9 * 60 + 15, 15 * 60 + 30)
    r = rng.normal(0.0, sd, (len(days), len(mins)))
    r[:, (mins >= 600) & (mins < 660)] += drift
    if shuffle:
        r = rng.permutation(r.ravel()).reshape(r.shape)
    close = 20000 * np.exp(np.cumsum(r.ravel()))
    open_ = np.r_[20000, close[:-1]]
    t = [pd.Timestamp(d) + pd.Timedelta(minutes=int(m)) for d in days for m in mins]
    df = pd.DataFrame({"time": t, "open": open_, "high": np.maximum(open_, close) * 1.00002,
                       "low": np.minimum(open_, close) * 0.99998, "close": close, "volume": 0, "oi": 0})
    if extra is not None:
        df = pd.concat([df, extra], ignore_index=True)
    p = store / "ext" / "upstox" / "index_1m"
    p.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p / f"{code}.parquet")


DAYS = rules.sessions("NSE", "2024-08-01", "2025-03-31")


def _run(tmp_path, **kw):
    _write_index(tmp_path / "store", "NIFTY", DAYS, **kw)
    lab = _lab(tmp_path)
    lab.save("intraday_hour", HOUR)
    return lab, intraday.run(lab, "intraday_hour", "NIFTY", "2025-01-01", costs="flat")


def test_planted_time_of_day_effect_is_found(tmp_path):
    lab, r = _run(tmp_path)
    assert r["passes"], r["verdict"]
    assert r["p_timing"] < 0.05 and r["dsr"] > 0.95
    assert r["exits"] == {"flat_after": r["trades_n"]}
    tod = {b["from"]: b for b in r["time_of_day"]}
    assert tod["10:00"]["per_session"] > 0 and tod["09:15"]["in_market"] == 0
    assert r["per_session"]["sessions"] == r["data"]["test_sessions"]
    assert r["periods_per_year"] == 252 * 375


def test_shuffled_minutes_are_not_found(tmp_path):
    _, r = _run(tmp_path, shuffle=True)
    assert not r["passes"]
    assert r["p_timing"] >= 0.05


def _px(rows, day="2025-01-02"):
    idx = pd.DatetimeIndex([pd.Timestamp(f"{day} {t}", tz="Asia/Kolkata") for t, *_ in rows])
    df = pd.DataFrame([r[1:] for r in rows], columns=["open", "high", "low", "close"], index=idx)
    df["volume"] = 0.0
    df["_session"] = pd.Timestamp(day)
    df["_mod"] = idx.hour * 60 + idx.minute
    df["_open"], df["_close"] = 555, 930
    return df


def test_stop_first_when_stop_and_target_share_a_bar(tmp_path):
    px = _px([("09:15", 100, 100, 100, 100), ("09:16", 100, 102, 98, 101), ("09:17", 101, 101, 101, 101)])
    sp = intraday.Spec(stop=0.01, target=0.01)
    s = intraday.simulate(px, np.array([1, 1, 1]), sp)
    t = s.trades[0]
    assert (t.entry_price, t.exit_price, t.exit_reason) == (100, 99, "stop")
    assert s.positions.tolist() == [0, 1, 0]
    assert len(s.trades) == 1


def test_gap_through_the_stop_fills_at_the_open():
    px = _px([("09:15", 100, 100, 100, 100), ("09:16", 100, 100.5, 99.5, 100),
              ("09:17", 97, 97.5, 96, 97), ("09:18", 97, 97, 97, 97)])
    s = intraday.simulate(px, np.array([1, 1, 1, 1]), intraday.Spec(stop=0.01))
    t = s.trades[0]
    assert (t.exit_price, t.exit_reason) == (97, "stop (gap through)")
    assert s.returns.sum() == pytest.approx(0.97 - 1)


def test_flat_by_close_and_next_open_fill():
    px = _px([("09:15", 100, 100, 100, 100), ("09:16", 101, 101, 101, 102), ("09:17", 103, 103, 103, 104)])
    s = intraday.simulate(px, np.array([1, 1, 1]), intraday.Spec(), np.full(3, 0.001), np.full(3, 0.002))
    t = s.trades[0]
    assert (t.entry_price, t.exit_price, t.exit_reason) == (101, 104, "session close")
    assert t.return_pct == pytest.approx(104 / 101 - 1 - 0.003)


def test_session_filter_drops_preopen_postclose_and_closed_days(tmp_path):
    day = DAYS[-1]
    sunday = pd.Timestamp("2025-03-30")
    extra = pd.DataFrame({"time": [day + pd.Timedelta(minutes=m) for m in range(540, 555)]
                          + [day + pd.Timedelta(minutes=m) for m in range(930, 940)]
                          + [sunday + pd.Timedelta(hours=10)],
                          "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0, "oi": 0})
    _write_index(tmp_path / "store", "NIFTY", DAYS[-5:], extra=extra)
    c = intraday.coverage(_lab(tmp_path), "NIFTY")
    assert c["dropped"] == {"closed_day": 1, "outside_session": 25, "no_session_rule": 0}
    assert c["bars"] == 5 * 375 and c["sessions"] == 5
    assert c["session_rows"] == ["IN-301"]


def test_us_session_is_new_york_time():
    utc = pd.DatetimeIndex(["2025-07-01 13:29", "2025-07-01 13:30", "2025-07-01 19:59",
                            "2025-07-01 20:00", "2025-01-02 14:29", "2025-01-02 14:30"], tz="UTC")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0,
                       "_src": 0}, index=utc.tz_convert("America/New_York"))
    out, info = intraday._sessions(df, "US", "America/New_York")
    kept = [str(t.tz_convert("UTC"))[:16] for t in out.index]
    assert kept == ["2025-07-01 13:30", "2025-07-01 19:59", "2025-01-02 14:30"]
    assert info["dropped"]["outside_session"] == 3


def test_periods_per_year_by_market():
    assert intraday.periods_per_year(resolve("NSE:NIFTY"), 1, "2025-06-02") == 252 * 375
    assert intraday.periods_per_year(resolve("NSE:NIFTY"), 5, "2025-06-02") == 252 * 75
    assert intraday.periods_per_year(resolve("US:AAPL"), 1, "2025-06-02") == 252 * 390
    assert intraday.periods_per_year(resolve("CRYPTO:BTC-USD"), 1, "2025-06-02") == 365 * 1440
    assert intraday.bars_per_session("NFO", "2026-12-08") == 390
    assert intraday.bars_per_session("NFO", "2026-09-01") == 385


def test_every_run_is_a_counted_intraday_trial(tmp_path):
    lab, r = _run(tmp_path)
    assert lab.ledger.count("NSE:NIFTY") == 1 and r["trials"]["n"] == 1
    r2 = intraday.run(lab, "intraday_hour", "NIFTY", "2025-01-01", costs="flat", bars="5m")
    assert lab.ledger.count("NSE:NIFTY") == 2 and r2["trials"]["n"] == 2
    intraday.run(lab, "intraday_hour", "NIFTY", "2025-01-01", costs="flat", bars="5m")
    assert lab.ledger.count("NSE:NIFTY") == 2
    assert lab.trial_counts(["NIFTY"])["NIFTY"]["n"] == 2
    assert [x["bars"] for x in intraday.runs(lab)] == ["5m", "5m", "1m"]


def test_lab_run_routes_minute_bars(tmp_path):
    _write_index(tmp_path / "store", "NIFTY", DAYS)
    lab = _lab(tmp_path)
    lab.save("intraday_hour", HOUR)
    out = lab.run("intraday_hour", ["NIFTY"], costs="flat", bars="15m")
    assert out[0]["bars"] == "15m" and out[0]["split"] == intraday.DEFAULT_SPLIT
    assert not (lab.root / "runs.jsonl").exists()


def test_spec_reads_settings_and_rejects_nonsense():
    sp = intraday.spec(intraday.EXAMPLES["intraday_push"], {"stop_pct": 0.5})
    assert sp.stop == pytest.approx(0.005) and sp.time_stop == 30 and sp.skip_first == 15
    with pytest.raises(ValueError):
        intraday.spec("# stop: wide\n")
    with pytest.raises(ValueError):
        intraday.spec("# window: 11:00-10:00\n")


def test_expiry_filter_needs_a_rule(tmp_path):
    days = rules.sessions("NSE", "2024-08-01", "2024-08-20")
    flags = intraday._expiry_days(resolve("NSE:NIFTY"), days)
    hit = [str(d.date()) for d, f in zip(days, flags) if f]
    assert hit == ["2024-08-01", "2024-08-08", "2024-08-14"]
    assert intraday._expiry_days(resolve("NSE:RELIANCE"), days) is None


def test_routes(tmp_path):
    from fastapi.testclient import TestClient

    import shunkan.server.api as api

    c = TestClient(api.create_app(plugins=[]))
    assert {e["name"] for e in c.get("/api/intraday/examples").json()["examples"]} == set(intraday.EXAMPLES)
    s = c.get("/api/intraday/session/US", params={"date": "2025-07-04"}).json()
    assert (s["open"], s["close"], s["closed"]) == ("09:30", "16:00", "Independence Day")
    assert c.post("/api/intraday/run", json={"model": "nope", "symbols": ["NIFTY"]}).status_code == 404


def test_session_permutation_rotates_inside_sessions():
    sid = np.repeat(np.arange(40), 10)
    pos = np.tile(np.r_[np.ones(2), np.zeros(8)], 40)
    bar = np.tile(np.r_[0.001, 0.001, np.zeros(8)], 40) + np.random.default_rng(0).normal(0, 1e-4, 400)
    p = intraday.session_permutation(pos, bar, sid, 2520, n=200)
    assert p.p_value < 0.05 and p.block_size == 10


def test_robustness_counts_every_cell(tmp_path):
    _write_index(tmp_path / "store", "NIFTY", DAYS)
    lab = _lab(tmp_path)
    lab.save("intraday_push", intraday.EXAMPLES["intraday_push"])
    r = intraday.robustness(lab, "intraday_push", "NIFTY", split="2025-01-01", costs="flat")
    wf = sum(1 for w in r["walk_forward"].values() if w["windows"])
    assert r["grid"]["cells"] == 36
    assert lab.ledger.count("NSE:NIFTY") == 36 + wf + 1 == r["run"]["trials"]["n"]
    assert [f["step"] for f in r["funnel"]][:4] == [
        "written hypothesis", "test Sharpe beats holding the session", "deflated Sharpe > 0.95",
        "timing p < 0.05"]
    assert intraday.runs(lab)[0]["trials"]["n"] == lab.ledger.count("NSE:NIFTY")


def test_points_are_money_per_unit_after_costs():
    px = _px([("09:15", 100, 100, 100, 100), ("09:16", 101, 101, 101, 102), ("09:17", 103, 103, 103, 104)])
    s = intraday.simulate(px, np.array([1, 1, 1]), intraday.Spec(), np.full(3, 0.001), np.full(3, 0.002))
    assert s.gross_points.tolist() == [0, 1, 2]
    assert s.points.sum() == pytest.approx(104 - 101 - 0.001 * 101 - 0.002 * 104)


def test_time_of_day_15_minute_buckets_in_money_per_lot(tmp_path):
    _write_index(tmp_path / "store", "NIFTY", DAYS)
    lab = _lab(tmp_path)
    lab.save("intraday_hour", HOUR)
    r, trades = intraday._run(lab, "intraday_hour", "NIFTY", "2025-01-01", "flat", None, None)
    tod, basis, money = r["time_of_day"], r["time_of_day_basis"], r["test_pnl"]
    assert intraday.TOD_MINUTES == 15 and basis["minutes"] == 15
    assert [b["from"] for b in tod[:3]] == ["09:15", "09:30", "09:45"] and tod[0]["to"] == "09:30"
    assert basis["pnl_unit"] == "lot" and basis["currency"] == "INR" and money["unit"] == "lot"
    assert "basis and roll not modelled" in " ".join(basis["notes"])
    lot = [rules.current("NSE", "lot:NIFTY", t.entry_time.date())["lot"] for t in trades]
    assert basis["lots"] == sorted(set(lot))
    c = intraday.FLAT_SIDE
    want = sum(n * (t.direction * (t.exit_price - t.entry_price) - c * (t.entry_price + t.exit_price))
               for n, t in zip(lot, trades))
    assert sum(b["pnl"] for b in tod) == pytest.approx(want) and money["net"] == pytest.approx(want)
    assert money["costs"] == pytest.approx(sum(n * c * (t.entry_price + t.exit_price)
                                               for n, t in zip(lot, trades)))
    assert money["cost_per_trade"] == pytest.approx(money["costs"] / len(trades))
    assert money["max_drawdown"] <= 0
    f = intraday._frame(lab, r["id"])
    assert sum(b["total_return"] for b in tod) == pytest.approx(f["ret"].sum())
    n = r["data"]["test_sessions"]
    assert r["per_session"]["pnl"]["sessions"] == n
    assert tod[3]["pnl_per_session"] == pytest.approx(tod[3]["pnl"] / n)


def test_money_falls_back_to_one_unit_without_a_lot_rule():
    inst = resolve("NIFTY")
    days = pd.DatetimeIndex([pd.Timestamp("2025-01-02")])
    lots, info = intraday.session_lots(inst, days)
    assert lots is not None and info["lots"]
    import dataclasses

    other = dataclasses.replace(inst, code="NOSUCHINDEX")
    lots, info = intraday.session_lots(other, days)
    assert lots is None and "names no lot" in info["why"]
    px = _px([("09:15", 100, 100, 100, 100), ("09:16", 101, 101, 101, 102), ("09:17", 103, 103, 103, 104)])
    s = intraday.simulate(px, np.array([1, 1, 1]), intraday.Spec())
    money, basis = intraday.pnl_basis(other, px, s, 15)
    assert basis["pnl_unit"] == "unit" and money["pnl"].sum() == pytest.approx(3.0)
    assert "per 1 unit" in basis["pnl"]


def test_session_histogram_traded_only_tails_folded():
    x = np.r_[np.zeros(30), np.linspace(-1.0, 1.0, 398), -50.0, 80.0]
    h = intraday._hist(x)
    assert h["of"] == "traded sessions"
    assert len(h["counts"]) == intraday.HIST_BINS and len(h["edges"]) == intraday.HIST_BINS + 1
    assert sum(h["counts"]) == 400
    assert h["clipped"]["below"] >= 1 and h["clipped"]["above"] >= 1
    assert h["edges"][0] > -50.0 and h["edges"][-1] < 80.0
    assert intraday._hist(np.zeros(5)) == {"edges": [], "counts": [], "of": "traded sessions"}


def _flat_session(day="2025-01-02", n=30, unit="us"):
    idx = pd.date_range(f"{day} 09:15", periods=n, freq="min", tz="Asia/Kolkata").as_unit(unit)
    df = pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 0.0},
                      index=idx)
    df["_session"] = pd.Timestamp(day)
    df["_mod"] = idx.hour * 60 + idx.minute
    df["_open"], df["_close"] = 555, 930
    return df


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_time_stop_fires_whatever_the_index_unit(unit):
    px = _flat_session(unit=unit)
    s = intraday.simulate(px, np.ones(len(px)), intraday.Spec(time_stop=5))
    t = s.trades[0]
    assert t.exit_reason == "time stop"
    assert (t.entry_time.strftime("%H:%M"), t.exit_time.strftime("%H:%M")) == ("09:16", "09:21")


def test_session_hold_buys_each_session_open():
    a, b = _flat_session("2025-01-02", 4), _flat_session("2025-01-03", 4)
    for px in (a, b):
        px.iloc[0, px.columns.get_loc("open")] = 99.0
    px = pd.concat([a, b])
    buy, sell = np.full(8, 0.001), np.full(8, 0.002)
    h = intraday.session_hold(px, buy, sell)
    assert [t.entry_time.strftime("%H:%M") for t in h.trades] == ["09:15", "09:15"]
    assert [t.entry_price for t in h.trades] == [99.0, 99.0]
    assert h.gross.sum() == pytest.approx(2 * (100 / 99 - 1))
    assert h.returns.sum() == pytest.approx(2 * (100 / 99 - 1 - 0.003))
    assert h.points.sum() == pytest.approx(2 * (1 - 0.001 * 99 - 0.002 * 100))
    on = intraday.session_hold(px, overnight=True)
    assert len(on.trades) == 1 and on.trades[0].bars_held == 8
    assert on.gross.sum() == pytest.approx(100 / 99 - 1)


def test_run_benchmark_holds_every_test_session_from_its_open(tmp_path):
    _, r = _run(tmp_path)
    assert r["hold"]["num_trades"] == r["data"]["test_sessions"]
    assert r["hold"]["exposure"] == pytest.approx(1.0)


def _write_ticks(store, name, day, minutes, price):
    d = store / "bars1m" / name
    d.mkdir(parents=True, exist_ok=True)
    t0 = pd.Timestamp(day, tz="Asia/Kolkata")
    m = [int((t0 + pd.Timedelta(minutes=x)).timestamp() // 60) for x in minutes]
    pd.DataFrame({"minute": m, "open": price, "high": price, "low": price, "close": price,
                  "volume": 10}).to_parquet(d / f"{day}.parquet")


def test_future_reads_its_own_front_future_ticks_never_the_index(tmp_path):
    store = tmp_path / "store"
    mins = range(9 * 60 + 15, 9 * 60 + 45)
    _write_ticks(store, "NIFTY", "2026-08-18", mins, 24206.75)
    lab = _lab(tmp_path)
    with pytest.raises(intraday.NoMinuteBars, match="NIFTYFUT"):
        intraday.load_minutes(lab, resolve("NFO:NIFTY"))
    _write_ticks(store, "NIFTYFUT", "2026-08-18", mins, 24248.8)
    df, info = intraday.load_minutes(lab, resolve("NFO:NIFTY"))
    assert set(df["close"]) == {24248.8}
    assert [s["source"] for s in info["sources"]] == [
        "store: tick-built 1-minute bars (bars1m/NIFTYFUT); the front future as streamed, rolls not "
        "adjusted"]
    idx, _ = intraday.load_minutes(lab, resolve("NSE:NIFTY"))
    assert set(idx["close"]) == {24206.75}


def test_coverage_with_no_bar_inside_a_session_says_so(tmp_path):
    _write_ticks(tmp_path / "store", "SBIN", "2025-01-02", range(20 * 60, 20 * 60 + 30), 800.0)
    with pytest.raises(intraday.NoMinuteBars, match="30 dropped"):
        intraday.coverage(_lab(tmp_path), "SBIN")


def test_intraday_push_enters_only_after_a_push(tmp_path):
    _write_index(tmp_path / "store", "NIFTY", DAYS[:40], sd=6e-4)
    code = intraday.EXAMPLES["intraday_push"]
    inst, px, _ = intraday.prepare(_lab(tmp_path), "NIFTY")
    from shunkan.script import run_script

    sig = run_script(code, px[["open", "high", "low", "close", "volume"]]).signal.to_numpy()
    sp = intraday.spec(code)
    s = intraday.simulate(px, sig, sp, entry_ok=intraday._entry_ok(px, sp, None))
    push = (px["close"].pct_change(20) > 0.003).to_numpy()
    pos = {t: i for i, t in enumerate(px.index)}
    starts = [pos[pd.Timestamp(t.entry_time)] for t in s.trades]
    assert starts and all(push[max(0, k - 30):k].any() for k in starts)
    assert len(s.trades) < 40 * 4 and s.reasons.get("time stop")


def test_bars_a_session_count_the_partial_last_bar(tmp_path):
    assert intraday.bars_per_session("NSE", "2025-06-02", 30) == 13
    assert intraday.bars_per_session("NSE", "2025-06-02", 15) == 25
    assert intraday.bars_per_session("NFO", "2026-09-01", 15) == 26
    assert intraday.bars_per_session("NFO", "2026-09-01", 30) == 13
    _write_index(tmp_path / "store", "NIFTY", DAYS[-3:])
    c = intraday.coverage(_lab(tmp_path), "NIFTY", "30m")
    assert c["bars_used"] == 3 * 13 and c["periods_per_year"] == 252 * 13


def test_time_of_day_buckets_follow_bars_longer_than_15_minutes(tmp_path):
    _write_index(tmp_path / "store", "NIFTY", DAYS)
    lab = _lab(tmp_path)
    _, px, _ = intraday.prepare(lab, "NIFTY", "30m")
    tod = intraday.time_of_day(np.zeros(len(px)), np.zeros(len(px)), px, bar_minutes=30)
    spans = [(b["from"], b["to"]) for b in tod]
    assert spans[:3] == [("09:15", "09:45"), ("09:45", "10:15"), ("10:15", "10:45")]
    assert spans[-1] == ("15:15", "15:30") and len(spans) == 13
    lab.save("intraday_hour", HOUR)
    r = intraday.run(lab, "intraday_hour", "NIFTY", "2025-01-01", costs="flat", bars="30m")
    assert r["time_of_day_basis"]["minutes"] == 30
    assert [b["from"] for b in r["time_of_day"][:2]] == ["09:15", "09:45"]


def test_cli_robust_leaves_bars_to_the_model_header(monkeypatch):
    from shunkan import cli

    seen = []
    monkeypatch.setattr(cli, "_lab_app", lambda: None)
    monkeypatch.setattr(intraday, "robustness", lambda *a, **k: seen.append(a[-1]) or {})
    assert cli.main(["lab", "robust", "m5", "NIFTY", "--json"]) == 0
    assert cli.main(["lab", "robust", "m5", "NIFTY", "--bars", "15m", "--json"]) == 0
    assert seen == [None, "15m"]


def test_daily_lab_routes_or_refuses_a_model_with_intraday_rules(tmp_path, monkeypatch):
    lab = _lab(tmp_path)
    lab.save("intraday_hour", HOUR)
    lab.save("windowed", "# hypothesis: x\n# window: 10:00-11:00\nlong_when(close > 0)\n")
    with pytest.raises(ValueError, match=r"daily Lab does not run: '# bars:' \(line \d+\), '# window:'"):
        lab.run("intraday_hour", ["NIFTY"], bars="1d")
    with pytest.raises(ValueError, match="daily Lab does not run"):
        lab.robustness("intraday_hour", "NIFTY")
    with pytest.raises(ValueError, match=r"'# window:' \(line 2\)"):
        lab.run("windowed", ["NIFTY"])
    assert not lab.runs_path.exists() and lab.ledger.count("NSE:NIFTY") == 0
    seen = []
    monkeypatch.setattr(intraday, "run", lambda lab_, name, s, cut, costs, cs, bars:
                        seen.append((name, bars)) or {"bars": bars})
    assert lab.run("intraday_hour", ["NIFTY"]) == [{"bars": "1m"}]
    assert lab.run("windowed", ["NIFTY"], bars="5m") == [{"bars": "5m"}]
    assert seen == [("intraday_hour", "1m"), ("windowed", "5m")]


def test_cli_lab_run_leaves_bars_to_the_model_header(tmp_path, monkeypatch, capsys):
    from shunkan import cli

    lab = _lab(tmp_path)
    lab.save("intraday_hour", HOUR)
    seen = []
    monkeypatch.setattr(cli, "_lab_app", lambda: lab)
    monkeypatch.setattr(intraday, "run", lambda *a: seen.append(a[-1]) or {"bars": a[-1]})
    assert cli.main(["lab", "run", "intraday_hour", "NIFTY", "--json"]) == 0
    assert seen == ["1m"]
    assert cli.main(["lab", "run", "intraday_hour", "NIFTY", "--bars", "1d"]) == 1
    assert "daily Lab does not run" in capsys.readouterr().out
