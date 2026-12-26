from datetime import date

import numpy as np
import pandas as pd
import pytest

from shunkan.backtest import costs
from shunkan.backtest.trials import TrialLedger
from shunkan.derivatives import black76
from shunkan.derivatives.sabr import sabr_iv
from shunkan.derivatives.synthetic import synthetic_chain
from shunkan.lab.options import fills, models, scenario, surface
from shunkan.lab.options.runner import Engine, OptionsLab
from shunkan.markets import resolve

R = 0.065


def chain_rows(chain, day) -> pd.DataFrame:
    t = chain.t_years
    out = []
    for right, px in (("CE", chain.call_ltp), ("PE", chain.put_ltp)):
        out.append(pd.DataFrame({"date": pd.Timestamp(day), "expiry": pd.Timestamp(chain.expiry),
                                 "strike": chain.strikes, "right": right, "close": px,
                                 "contracts": 100, "oi": 1000, "t": t, "df": np.exp(-R * t),
                                 "forward": chain.spot * np.exp(R * t)}))
    f = pd.concat(out, ignore_index=True)
    f["iv"], f["code"] = black76.implied_vol(f["close"], f["forward"], f["strike"], f["t"], f["df"],
                                             f["right"] == "CE")
    return f


def test_synthetic_chain_round_trips_through_surface_points():
    ch = synthetic_chain("NIFTY", spot=23200.0, expiry=date.today() + pd.Timedelta(days=30).to_pytimedelta())
    pts = surface.otm_points(chain_rows(ch, date.today()))
    fwd = ch.spot * np.exp(R * ch.t_years)
    calls = pts[pts["right"] == "CE"]
    want = pd.Series(ch.call_iv, index=ch.strikes)
    assert (calls["strike"] >= fwd).all() and (pts[pts["right"] == "PE"]["strike"] < fwd).all()
    good = calls[calls["delta"] > 0.02]
    assert np.allclose(good["iv"], want.loc[good["strike"]].to_numpy(), atol=2e-3)
    out = surface.build(pts)
    assert out["expiries"][0]["fit"] is not None and len(out["points"]) == len(pts)


def test_sabr_fit_error_small_on_a_sabr_smile():
    f, t = 22000.0, 30 / 365
    k = f * np.exp(np.linspace(-0.12, 0.10, 25))
    iv = sabr_iv(f, k, t, alpha=0.15 * f ** 0.5, beta=0.5, rho=-0.4, nu=0.8)
    rows = pd.DataFrame({"expiry": pd.Timestamp("2025-04-01"), "t": t, "forward": f, "df": 1.0,
                         "strike": k, "right": np.where(k >= f, "CE", "PE"), "iv": iv, "oi": 100})
    out = surface.build(surface.otm_points(rows))
    fit = out["expiries"][0]["fit"]
    assert fit["rmse_vol_pts"] < 0.05 and abs(fit["rho"] + 0.4) < 0.05
    g = out["grid"]
    row30 = g["iv"][g["dte"].index(30)]
    assert row30[g["k"].index(0.0)] == pytest.approx(float(sabr_iv(f, f, t, 0.15 * f ** 0.5, 0.5, -0.4, 0.8)),
                                                     abs=2e-3)
    assert all(v is None for v in g["iv"][g["dte"].index(365)])


def test_surface_grid_29_points_and_quoted_k_range_per_expiry():
    f, rows = 22000.0, []
    for dte, lo, hi in ((7, -0.05, 0.04), (30, -0.12, 0.10)):
        t = dte / 365
        k = f * np.exp(np.linspace(lo, hi, 21))
        iv = sabr_iv(f, k, t, alpha=0.15 * f ** 0.5, beta=0.5, rho=-0.4, nu=0.8)
        rows.append(pd.DataFrame({"expiry": pd.Timestamp("2025-04-01") + pd.Timedelta(days=dte), "t": t,
                                  "forward": f, "df": 1.0, "strike": k,
                                  "right": np.where(k >= f, "CE", "PE"), "iv": iv, "oi": 100}))
    pts = surface.otm_points(pd.concat(rows, ignore_index=True))
    out = surface.build(pts)
    g, be = out["grid"], out["grid"]["by_expiry"]
    assert len(surface.GRID_K) == 29 and g["k"][0] == -0.15 and g["k"][-1] == 0.15 and 0.0 in g["k"]
    assert np.allclose(np.diff(g["k"]), 0.3 / 28, atol=1e-4) and len(be["iv"][0]) == 29
    for e, (_, q) in zip(out["expiries"], pts.groupby("expiry", sort=True)):
        assert (e["k_min"], e["k_max"]) == (q["k"].min(), q["k"].max())
    assert be["k_min"] == [e["k_min"] for e in out["expiries"]] and be["expiry"] == [e["expiry"] for e in out["expiries"]]
    assert be["k_min"][0] == pytest.approx(-0.05) and be["k_max"][1] == pytest.approx(0.10)


def _history(start="2025-01-01", end="2025-06-30", iv=0.15, seed=3):
    """Weekly Thursday expiries, a random-walk spot, Black-76 closes at a flat IV."""
    days = pd.bdate_range(start, end)
    rng = np.random.default_rng(seed)
    spot = pd.Series(22000 * np.exp(np.cumsum(rng.normal(0, 0.008, len(days)))), index=days)
    exps = pd.date_range(start, pd.Timestamp(end) + pd.Timedelta(days=40), freq="W-THU")
    rows = []
    for d in days:
        s = spot[d]
        k = np.round(s / 50) * 50 + 50 * np.arange(-20, 21)
        for e in exps:
            n = (e - d).days
            if n < 0 or n > 35:
                continue
            t = n / 365
            for right in ("CE", "PE"):
                if n == 0:
                    px = np.maximum(s - k, 0) if right == "CE" else np.maximum(k - s, 0)
                    dl = np.full(len(k), np.nan)
                else:
                    px = black76.price(s, k, t, 1.0, iv, right == "CE")
                    dl = black76.greeks(s, k, t, 1.0, iv, right == "CE")["delta"]
                px = np.round(px / 0.05) * 0.05
                rows.append(pd.DataFrame({"date": d, "expiry": e, "strike": k, "right": right,
                                          "close": px, "contracts": np.where(px > 0, 100, 0),
                                          "forward": s, "delta": dl}))
    settle = {d: (float(spot[d]), "synthetic") for d in days}
    return pd.concat(rows, ignore_index=True), settle, spot


def _engine(**kw):
    rows, settle, spot = _history(**kw)
    return Engine(resolve("NIFTY"), rows=rows, settle=settle), rows, spot


STRADDLE = {"structure": "straddle", "side": "short", "hypothesis": "test",
            "entry": {"dte": 7, "dte_tol": 0}, "strikes": {"by": "atm"},
            "spread": {"measure": False, "fractions": [0.02, 0.01, 0.005, 0.002]}}
CALENDAR = {**STRADDLE, "structure": "calendar", "side": "long", "strikes": {"by": "atm", "right": "CE", "far_dte": 14}}


def test_short_straddle_matches_hand_computed_pnl_with_costs():
    eng, rows, spot = _engine()
    spec = models.normalise(STRADDLE)
    sm = eng.spread_model(spec)
    d = pd.Timestamp("2025-01-09")
    t = eng.trade(spec, d, sm)
    e = pd.Timestamp("2025-01-16")
    assert t.expiry == e and t.kind == "settle"
    k = t.legs[0][2]
    day = rows[(rows["date"] == d) & (rows["expiry"] == e) & (rows["strike"] == k)]
    c = float(day[day["right"] == "CE"]["close"].iloc[0])
    p = float(day[day["right"] == "PE"]["close"].iloc[0])
    lot = t.lot
    assert lot == 75
    fc, fp = c - sm.half(c, d)[0], p - sm.half(p, d)[0]
    entry = costs.cost_of([costs.Fill("SELL", fc, lot), costs.Fill("SELL", fp, lot)], on=d.date(), strict=True).total
    s = spot[e]
    intrinsic = abs(s - k)
    want = (fc + fp - intrinsic) * lot - entry
    assert t.pnl_spread == pytest.approx(want, rel=1e-9)
    entry_close = costs.cost_of([costs.Fill("SELL", c, lot), costs.Fill("SELL", p, lot)], on=d.date(), strict=True).total
    assert t.pnl_close == pytest.approx((c + p - intrinsic) * lot - entry_close, rel=1e-9)
    daily = sum(b for _, b in t.days.values())
    assert daily == pytest.approx(t.pnl_spread, rel=1e-9)
    assert t.capital_basis.startswith("assumed")


def test_trade_lot_is_the_contracts_own_bhavcopy_lot_not_the_trade_date_rule():
    rows, settle, _ = _history()
    d, e = pd.Timestamp("2025-01-09"), pd.Timestamp("2025-01-16")
    rows["lot"] = np.where(rows["expiry"] <= e, 25.0, 75.0)
    eng = Engine(resolve("NIFTY"), rows=rows, settle=settle)
    spec = models.normalise(STRADDLE)
    t = eng.trade(spec, d, eng.spread_model(spec))
    assert (t.lot, t.lot_source) == (25, "bhavcopy contract lot")
    cal = models.normalise(CALENDAR)
    assert eng.trade(cal, d, eng.spread_model(cal)) is None
    assert any("different contract lots" in n for n in eng.notes)
    rows.loc[(rows["expiry"] == e) & (rows["date"] >= pd.Timestamp("2025-01-14")), "lot"] = 50.0
    eng = Engine(resolve("NIFTY"), rows=rows, settle=settle)
    assert eng.trade(spec, d, eng.spread_model(spec)) is None
    assert any("lot changed while the trade was open" in n for n in eng.notes)


def test_calendar_far_leg_untraded_at_near_expiry_closes_at_its_next_print_never_a_stale_close():
    rows, settle, spot = _history()
    d, near, far = pd.Timestamp("2025-01-09"), pd.Timestamp("2025-01-16"), pd.Timestamp("2025-01-23")
    spec = models.normalise(CALENDAR)
    k = Engine(resolve("NIFTY"), rows=rows, settle=settle).trade(spec, d, fills.SpreadModel("NIFTY", measure=False)).legs[0][2]
    leg = (rows["expiry"] == far) & (rows["strike"] == k) & (rows["right"] == "CE")

    def run(gap_to):
        r = rows.copy()
        r.loc[leg & (r["date"] > d) & (r["date"] <= gap_to), "contracts"] = 0
        eng = Engine(resolve("NIFTY"), rows=r, settle=settle)
        t = eng.trade(spec, d, eng.spread_model(spec))
        v0 = t.premium
        xc = (t.pnl_close + t.charges_close) / t.lot + v0
        return t, xc, r

    t, xc, r = run(pd.Timestamp("2025-01-17"))
    nxt = pd.Timestamp("2025-01-20")
    want = -max(spot[near] - k, 0) + float(r[leg & (r["date"] == nxt)]["close"].iloc[0])
    assert t.kind == "settle" and t.exit == nxt and "closed 2025-01-20" in t.settle_source
    assert xc == pytest.approx(want, abs=1e-9)
    assert sum(b for _, b in t.days.values()) == pytest.approx(t.pnl_spread, rel=1e-9)
    t, xc, _ = run(pd.Timestamp("2025-01-22"))
    assert t.exit == far and "held and settled 2025-01-23" in t.settle_source
    assert xc == pytest.approx(-max(spot[near] - k, 0) + max(spot[far] - k, 0), abs=1e-9)
    assert sum(b for _, b in t.days.values()) == pytest.approx(t.pnl_spread, rel=1e-9)


def test_rule_lot_is_labelled_as_the_trade_date_rule():
    eng, _, _ = _engine()
    spec = models.normalise(STRADDLE)
    t = eng.trade(spec, pd.Timestamp("2025-01-09"), eng.spread_model(spec))
    assert t.lot == 75 and "in force on the trade date 2025-01-09" in t.lot_source
    assert any("lot from the dated rule" in n for n in eng.notes)


def test_stock_settlement_never_reads_the_adjusted_history_close(monkeypatch):
    from shunkan.lab.options import data

    rows, _, _ = _history()
    seen = {}
    monkeypatch.setattr(data, "history_close", lambda code: pd.Series([1.0], index=[pd.Timestamp("2025-01-16")]))
    def underlying(sym, days, root, hist):
        seen[sym] = hist
        return {}

    monkeypatch.setattr(data, "underlying", underlying)
    Engine(resolve("RELIANCE"), rows=rows)
    Engine(resolve("NIFTY"), rows=rows)
    assert seen["RELIANCE"] is None and seen["NIFTY"] is not None


def test_surface_lot_is_one_only_when_every_shown_expiry_carries_it(monkeypatch):
    from shunkan.lab.options import data
    from shunkan.server import routes_options

    day = pd.Timestamp("2024-12-02")
    e1, e2 = pd.Timestamp("2024-12-05"), pd.Timestamp("2025-01-02")
    monkeypatch.setattr(data, "contract_lots", lambda sym, days, root=None, typed=None: {(day, e1): 25, (day, e2): 75})
    out = {"date": "2024-12-02", "expiries": [{"expiry": "2024-12-05"}, {"expiry": "2025-01-02"}]}
    lot, src, lots = routes_options._lots("NIFTY", out, "NSE")
    assert lot is None and "different lots" in src and lots == {"2024-12-05": 25, "2025-01-02": 75}
    lot, src, _ = routes_options._lots("NIFTY", {**out, "expiries": [{"expiry": "2024-12-05"}]}, "NSE")
    assert (lot, src) == (25, "bhavcopy contract lot")
    monkeypatch.setattr(data, "contract_lots", lambda sym, days, root=None, typed=None: {})
    lot, src, _ = routes_options._lots("NIFTY", out, "NSE")
    assert lot == 75 and "IN-153" in src and "trade date" in src


def test_option_charges_come_from_the_dated_registry_rows():
    from shunkan.lab.options import charges

    notes: set = set()
    leg = [("SELL", 100.0, 40)]
    nifty, fin = charges.india("NIFTY"), charges.india("FINNIFTY")
    turn = 100.0 * 40
    for day, txn in ((pd.Timestamp("2022-06-15"), 0.00053), (pd.Timestamp("2024-06-12"), 0.000495)):
        r = charges.rates(day, "NIFTY", notes)
        assert r["txn"] == txn
        fees = 20.0 + (txn + r["ipft"] + r["sebi"]) * turn
        assert nifty(day, leg, [], notes) == pytest.approx(fees * 1.18 + r["stt"] * turn, rel=1e-12)
    d = pd.Timestamp("2022-06-15")
    assert nifty(d, leg, [], notes) - fin(d, leg, [], notes) == pytest.approx(0.00053 * turn * 1.18, rel=1e-9)
    assert nifty(pd.Timestamp("2019-06-27"), [], [(50.0, 75, 11800.0)], notes) == pytest.approx(0.00125 * 11800 * 75)
    assert nifty(pd.Timestamp("2019-09-26"), [], [(50.0, 75, 11800.0)], notes) == pytest.approx(0.00125 * 50 * 75)
    assert any("stamp:index_options: days before its first registry row" in n for n in notes)


def test_stop_exits_on_the_first_full_mark_past_the_loss():
    eng, _, _ = _engine()
    spec = models.normalise({**STRADDLE, "exits": {"stop_pct": 1}})
    t = eng.trade(spec, pd.Timestamp("2025-01-09"), eng.spread_model(spec))
    assert t.kind in ("stop", "settle")
    if t.kind == "stop":
        assert t.exit < t.expiry


def test_scenario_centre_is_todays_mark():
    legs = [{"right": "CE", "strike": 22000, "qty": -1, "days": 10, "iv": 0.14},
            {"right": "PE", "strike": 22000, "qty": -1, "days": 10, "iv": 0.16}]
    g = scenario.grid(legs, 22100.0, multiplier=75)
    i, j = g["iv_pts"].index(0), g["spot_pct"].index(0)
    assert g["matrices"][0]["pnl"][i][j] == 0
    want = -(black76.price(22100, 22000, 10 / 365, 1.0, 0.14, True)
             + black76.price(22100, 22000, 10 / 365, 1.0, 0.16, False)) * 75
    assert g["mark"] == pytest.approx(float(want))
    assert g["greeks_at_centre"]["gamma"] < 0 and g["greeks_at_centre"]["theta"] > 0
    far = g["matrices"][-1]["pnl"][i][j]
    assert far > 0


def test_scenario_from_store_reprices_stored_closes_at_their_own_discount(monkeypatch):
    from shunkan.lab.options import data

    day, f, k = date(2026, 11, 25), 26000.0, 26000.0
    rows = []
    for n in (34, 398):
        t, iv = n / 365, 0.13
        df = float(np.exp(-0.055 * t))
        for right in ("CE", "PE"):
            px = float(black76.price(f, k, t, df, iv, right == "CE"))
            rows.append({"date": pd.Timestamp(day), "expiry": pd.Timestamp(day) + pd.Timedelta(days=n),
                         "strike": k, "right": right, "close": px, "forward": f, "t": t, "df": df, "iv": iv})
    monkeypatch.setattr(data, "iv_rows", lambda *a, **kw: (pd.DataFrame(rows), {"source": "test"}))
    for r in rows[::2]:
        legs = [{"right": x, "strike": k, "qty": 1, "expiry": str(r["expiry"].date())} for x in ("CE", "PE")]
        g = scenario.from_store("NIFTY", day, legs, multiplier=65)
        assert g["pnl_vs_entry"] == pytest.approx(0.0, abs=1e-6)
        assert g["mark"] == pytest.approx(g["entry_value"], rel=1e-12)
        assert g["leg_rates"][0] == pytest.approx(0.055)


def test_trial_count_increments_per_distinct_spec(tmp_path):
    eng, _, _ = _engine(start="2024-07-01", end="2025-06-30")
    lab = OptionsLab(tmp_path / "olab", TrialLedger(None))
    lab.fixed[eng.inst.id] = eng
    a = lab.run("NIFTY", spec=dict(STRADDLE), split="2025-01-01", n_perm=200)
    assert a["trials"]["n"] == 1 and a["family"] == "options"
    b = lab.run("NIFTY", spec={**STRADDLE, "exits": {"stop_pct": 100}}, split="2025-01-01", n_perm=200)
    assert b["trials"]["n"] == 2
    c = lab.run("NIFTY", spec=dict(STRADDLE), split="2025-01-01", n_perm=200)
    assert c["trials"]["n"] == 2
    assert a["gate"] in ("PASS", "FAIL") and a["p_timing"] is not None
    assert "assumed: 15% of the underlying notional" in " ".join(a["assumptions"])
    assert len(lab.runs()) == 3 and lab.get(a["id"])["id"] == a["id"]


def test_spread_counts_are_the_rules_own_fills_not_the_timing_pool(tmp_path):
    eng, _, _ = _engine(start="2024-07-01", end="2025-06-30")
    lab = OptionsLab(tmp_path / "olab", TrialLedger(None))
    lab.fixed[eng.inst.id] = eng
    r = lab.run("NIFTY", spec=dict(STRADDLE), split="2025-01-01", n_perm=50)
    n = r["build"]["trades"] + r["test"]["trades"]
    assert r["build"]["exits"] == {"settle": r["build"]["trades"]} and r["timing"]["pool"] > r["test"]["trades"]
    assert r["fills"]["used"] == {"assumed spread": 2 * n}
    assert f"assumed spread on {2 * n} of the rule's fills" in " ".join(r["assumptions"])


def test_open_at_end_is_one_position_and_nothing_opens_after_it():
    rows, settle, _ = _history(end="2025-06-30")
    rows = rows[rows["date"] <= pd.Timestamp("2025-06-25")]
    eng = Engine(resolve("NIFTY"), rows=rows, settle=settle)
    spec = models.normalise({**STRADDLE, "entry": {"dte": 20, "dte_tol": 10}})
    tr = eng.trades(spec, eng.spread_model(spec))
    after = [d for d in eng.book.days if d > tr[-1].exit]
    assert len(after) > 1 and all(eng.trade(spec, d, eng.spread_model(spec)) is None for d in after)
    eng.open_at_end = 0
    eng.trades(spec, eng.spread_model(spec))
    assert eng.open_at_end == 1


def test_grid_with_two_axes_counts_every_cell_and_gives_pbo(tmp_path):
    eng, _, _ = _engine(start="2024-01-01", end="2025-06-30")
    lab = OptionsLab(tmp_path / "olab", TrialLedger(None))
    lab.fixed[eng.inst.id] = eng
    r = lab.run("NIFTY", spec=dict(STRADDLE), split="2025-01-01", n_perm=100,
                grid={"exits.stop_pct": [50, 100], "entry.dte": [5, 7]})
    assert len(r["grid"]) == 4 and r["pbo"]["n_configs"] == 4
    assert r["trials"]["n"] == 5


def test_hypothesis_required_and_bad_fields_refused():
    with pytest.raises(models.NoHypothesis):
        models.normalise({"structure": "straddle"})
    with pytest.raises(ValueError):
        models.normalise({**STRADDLE, "exits": {"tp": 5}})
    assert all(models.get(n)["hypothesis"] for n in models.BUILTIN)


def test_strike_rule_a_structure_cannot_use_is_refused_not_relabelled():
    for st, by in (("straddle", "delta"), ("calendar", "points"), ("strangle", "atm"),
                   ("iron_condor", "atm"), ("vertical", "atm")):
        with pytest.raises(ValueError, match="strikes.by"):
            models.normalise({**STRADDLE, "structure": st, "strikes": {"by": by}})
    s = models.normalise({**STRADDLE, "structure": "strangle", "strikes": {"delta": 0.2}})
    assert s["strikes"]["by"] == "delta" and "0.2 delta" in models.describe(s)
    assert all(models.get(n) for n in models.BUILTIN)


def test_spread_model_labels_assumed_and_measures_roll(tmp_path):
    sm = fills.SpreadModel("NIFTY", measure=True, store=tmp_path)
    h, src = sm.half(100.0, "2025-01-09")
    assert src == "assumed spread" and h == pytest.approx(0.5)
    rng = np.random.default_rng(0)
    mid = 100 + np.cumsum(rng.normal(0, 0.02, 200))
    px = mid + np.where(rng.random(200) < 0.5, 0.5, -0.5)
    assert fills.roll(px) == pytest.approx(0.5, rel=0.25)


def test_us_strategy_run_is_refused_without_stored_history():
    with pytest.raises(ValueError, match="no stored option history"):
        Engine(resolve("US:SPY"))


def test_routes_answer(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from shunkan.server import routes_options

    app = FastAPI()
    app.include_router(routes_options.router(TrialLedger(None), tmp_path))
    c = TestClient(app)
    assert {m["name"] for m in c.get("/api/options/models").json()["models"]} == set(models.BUILTIN)
    body = {"forward": 22000, "legs": [{"right": "CE", "strike": 22000, "qty": 1, "days": 7, "iv": 0.15}]}
    r = c.post("/api/options/scenario", json=body).json()
    assert r["matrices"][0]["pnl"][r["iv_pts"].index(0)][r["spot_pct"].index(0)] == 0
    assert c.post("/api/options/run", json={"symbol": "NIFTY", "model": "nope"}).status_code == 400
    for drop in ("iv", "strike"):
        leg = {k: v for k, v in body["legs"][0].items() if k != drop}
        r = c.post("/api/options/scenario", json={**body, "legs": [leg]})
        assert r.status_code == 400 and f"needs {drop}" in r.json()["detail"]
    r = c.post("/api/options/scenario", json={"symbol": "NIFTY", "date": "2026-11-25",
                                              "legs": [{"right": "CE", "strike": 26000, "qty": 1}]})
    assert r.status_code == 400 and "needs expiry" in r.json()["detail"]
    assert c.get("/api/options/surface/US:SPY").status_code == 400
    assert c.get("/api/options/surface/US:SPY/history").json()["detail"].endswith("live chain, no stored history")
    btc = c.get("/api/options/surface/BTC-USD/history")
    assert btc.status_code == 400 and btc.json()["detail"].startswith("no option source for BTC-USD")


def test_us_live_surface_from_a_chain_is_labelled_no_history():
    from types import SimpleNamespace

    exp = (pd.Timestamp(date.today()) + pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    k = np.arange(400.0, 601.0, 10.0)
    t = (pd.Timestamp(exp) - pd.Timestamp(date.today())).days / 365

    def side(call):
        px = black76.price(500.0, k, t, 1.0, 0.2, call)
        return pd.DataFrame({"strike": k, "bid": px - 0.02, "ask": px + 0.02, "openInterest": 10})

    tk = SimpleNamespace(options=(exp,),
                         option_chain=lambda e: SimpleNamespace(calls=side(True), puts=side(False)))
    out = surface.live("SPY", ticker=tk)
    assert out["history"] == "live chain, no stored history"
    assert out["expiries"][0]["forward"] == pytest.approx(500.0, abs=0.05)
    ivs = [p["iv"] for p in out["points"] if abs(p["k"]) < 0.1]
    assert np.allclose(ivs, 0.2, atol=0.01)
