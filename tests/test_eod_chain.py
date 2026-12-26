"""The keyless chain: the last stored F&O bhavcopy session, labelled as what it is.

No broker means no live chain. Shunkan then builds the chain from the exchange's
own end-of-day file and says so on every screen, or refuses and names the
command that fills the store. It asks the public chain at www.nseindia.in only
when the caller opts in.
"""

from __future__ import annotations

import json
import math
import zipfile
from datetime import date, datetime, time

import numpy as np
import pytest

from shunkan.data import chains, fo_bhav, index_bars, nse, nse_www, rates
from shunkan.data.chains import ChainUnavailable, eod_chain, get_chain
from shunkan.data.provider import DataError, SyntheticProvider
from shunkan.derivatives import black76
from shunkan.markets import IST

R = 0.065
LOT = 65
D = date(2026, 11, 20)
PREV = date(2026, 11, 19)
W1, W2 = date(2026, 11, 24), date(2026, 12, 1)
STRIKES = range(25500, 26200, 100)
COLS = ["TradDt", "BizDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId", "ISIN",
        "TckrSymb", "SctySrs", "XpryDt", "FininstrmActlXpryDt", "StrkPric", "OptnTp",
        "FinInstrmNm", "OpnPric", "HghPric", "LwPric", "ClsPric", "LastPric",
        "PrvsClsgPric", "UndrlygPric", "SttlmPric", "OpnIntrst", "ChngInOpnIntrst",
        "TtlTradgVol", "TtlTrfVal", "TtlNbOfTxsExctd", "SsnId", "NewBrdLotQty",
        "Rmks", "Rsvd1", "Rsvd2", "Rsvd3", "Rsvd4"]
LEGACY_HEADER = ("INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,"
                 "SETTLE_PR,CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,")


def _row(day, tp, expiry, strike, right, close, oi, chg, vol, und):
    v = dict.fromkeys(COLS, "")
    v.update(TradDt=f"{day}", BizDt=f"{day}", Sgmt="FO", Src="NSE", FinInstrmTp=tp,
             TckrSymb="NIFTY", XpryDt=f"{expiry}", FininstrmActlXpryDt=f"{expiry}",
             StrkPric=strike, OptnTp=right, OpnPric=close, HghPric=close, LwPric=close,
             ClsPric=close, SttlmPric=close, OpnIntrst=str(oi), ChngInOpnIntrst=str(chg),
             TtlTradgVol=str(vol), UndrlygPric=str(und), NewBrdLotQty=str(LOT), SsnId="F1")
    return ",".join(v[k] for k in COLS)


def _zip(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(path.name[:-4], text)


def udiff(root, day=D, und=25800.6, iv=0.12, untraded=(25500, "CE"), closes=None,
          basis=0.0):
    rows = [_row(day, "IDO", day, "25800.00", "CE", "1.0", 650, 0, 10, und)]
    for expiry in (W1, W2):
        t = (expiry - day).days / 365
        df = math.exp(-R * t)
        fwd = und / df + basis
        for k in STRIKES:
            for right in ("CE", "PE"):
                px = float(black76.price(fwd, float(k), t, df, iv, right == "CE"))
                vol = 0 if (k, right) == untraded else 40
                px = (closes or {}).get((expiry, k, right), px)
                rows.append(_row(day, "IDO", expiry, f"{k}.00", right,
                                 "999.00" if vol == 0 else f"{px:.6f}",
                                 1000 * LOT + k // 100, -2 * LOT if right == "PE" else 3 * LOT,
                                 vol, und))
    p = fo_bhav.raw_dir(root) / f"{day:%Y}" / f"BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    _zip(p, "\n".join([",".join(COLS), *rows]) + "\n")


def legacy(root, day=date(2024, 6, 4), expiry=date(2024, 6, 6)):
    stamp = day.strftime("%d-%b-%Y").upper()
    exp = expiry.strftime("%d-%b-%Y")
    rows = [f"OPTIDX,NIFTY,{exp},{k},{r},10,10,10,10,10,5,1,{7500 + k // 100},0,{stamp},"
            for k in (22000, 22100) for r in ("CE", "PE")]
    mon = day.strftime("%b").upper()
    p = fo_bhav.raw_dir(root) / f"{day:%Y}" / f"fo{day:%d}{mon}{day:%Y}bhav.csv.zip"
    _zip(p, "\n".join([LEGACY_HEADER, *rows]) + "\n")


def index_bar(root, day, close):
    p = index_bars.path_for(day, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,"
                 "Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,"
                 f"Div Yield\nNifty 50,{day:%d-%m-%Y},{close},{close},{close},{close},0,0,-,-,-,-,-\n")


@pytest.fixture(autouse=True)
def flat_rate(monkeypatch):
    monkeypatch.setattr(rates, "table", lambda: (np.array(["2018-08-01"], dtype="datetime64[D]"),
                                                 np.array([R])))


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("shunkan.store.store.STORE_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def keyless(store, monkeypatch):
    """Online, no broker, and any request to the www host fails the test."""
    monkeypatch.delenv("SHUNKAN_OFFLINE", raising=False)
    monkeypatch.setattr("shunkan.data.brokers.get_broker", lambda: None)
    www = []

    def no_www(*a, **k):
        www.append(a)
        raise AssertionError("the www host was asked")

    monkeypatch.setattr(nse_www, "get_json", no_www)
    monkeypatch.setattr(nse, "fetch_nse_chain", no_www)
    chains._resolve.cache.clear()
    yield www
    chains._resolve.cache.clear()


def test_no_broker_serves_the_last_stored_session_labelled_end_of_day(keyless, store):
    udiff(store, PREV, und=25700.0)
    udiff(store, D)
    c = get_chain("nifty")
    assert c.source == "NSE F&O bhavcopy close, 20-Nov-2026"
    assert c.session == D and c.is_model is False
    assert c.as_of == datetime.combine(D, time(15, 30), IST)
    assert c.spot == 25800.6 and c.expiry == W1 and c.expiries == [W1, W2]
    assert c.t_years == pytest.approx(4 / 365)
    assert c.lot_size == LOT and "20-Nov-2026" in c.lot_size_source
    assert list(c.strikes) == [float(k) for k in STRIKES]
    assert c.call_oi[1] == 1000 * LOT + 256 and c.put_oi_change[0] == -2 * LOT
    assert c.call_volume[1] == 40 * LOT
    np.testing.assert_allclose(c.put_iv, 0.12, atol=1e-6)
    np.testing.assert_allclose(c.call_iv[1:], 0.12, atol=1e-6)
    assert math.isnan(c.call_ltp[0]) and math.isnan(c.call_iv[0])
    assert c.source_trail == ["Kite: no broker connected"]
    assert keyless == []


def test_a_listed_expiry_is_served_and_the_contract_expiring_that_day_is_not(keyless, store):
    udiff(store, D)
    assert get_chain("NIFTY", W2).expiry == W2
    assert D not in get_chain("NIFTY").expiries


def test_an_expiry_the_session_does_not_list_is_refused_naming_both(keyless, store):
    udiff(store, D)
    with pytest.raises(DataError, match="20-Nov-2026.*29-Dec-2026"):
        eod_chain("NIFTY", date(2026, 12, 29))
    with pytest.raises(ChainUnavailable, match="29-Dec-2026"):
        get_chain("NIFTY", date(2026, 12, 29))


def _live_stand_in(calls):
    def fetch(symbol, expiry=None):
        calls.append((symbol, expiry))
        c = eod_chain(symbol, root=None)
        c.session, c.source = None, "NSE option chain"
        return c
    return fetch


def test_the_live_public_chain_is_asked_only_when_opted_in(keyless, store, monkeypatch):
    udiff(store, D)
    calls = []
    monkeypatch.setattr(nse, "fetch_nse_chain", _live_stand_in(calls))
    monkeypatch.setattr("shunkan.data.kite_fno.cached_lot_size", lambda s, e: (LOT, "NFO dump"))
    monkeypatch.delenv("SHUNKAN_LIVE_CHAIN", raising=False)
    assert get_chain("NIFTY").session == D and calls == []
    c = get_chain("NIFTY", live=True)
    assert c.source == "NSE option chain" and c.session is None and calls == [("NIFTY", None)]
    monkeypatch.setenv("SHUNKAN_LIVE_CHAIN", "1")
    chains._resolve.cache.clear()
    assert get_chain("NIFTY").source == "NSE option chain" and len(calls) == 2


def test_a_refused_live_chain_is_named_and_falls_to_end_of_day(keyless, store, monkeypatch):
    udiff(store, D)

    def blocked(symbol, expiry=None):
        raise DataError("NSE API blocked or unavailable: breaker open until 18:30 IST")

    monkeypatch.setattr(nse, "fetch_nse_chain", blocked)
    c = get_chain("NIFTY", live=True)
    assert c.session == D
    assert c.source_trail[-1].startswith("NSE: NSE API blocked")


def test_without_opt_in_the_refusal_says_how_to_ask_the_live_chain(keyless, monkeypatch):
    monkeypatch.delenv("SHUNKAN_LIVE_CHAIN", raising=False)
    with pytest.raises(ChainUnavailable, match="--live or set SHUNKAN_LIVE_CHAIN=1"):
        get_chain("NIFTY")
    assert keyless == []


def test_kite_refusal_is_named_and_the_chain_falls_to_end_of_day(keyless, store, monkeypatch):
    from shunkan.data.brokers import KiteProvider

    class Dead(KiteProvider):
        def __init__(self):
            pass

    def refused(*a, **k):
        raise DataError("Kite HTTP 403 on /quote")

    monkeypatch.setattr("shunkan.data.brokers.get_broker", lambda: Dead())
    monkeypatch.setattr("shunkan.data.kite_fno.kite_option_chain", refused)
    udiff(store, D)
    c = get_chain("NIFTY")
    assert c.session == D
    assert c.source_trail[0].startswith("Kite: 403")


def test_an_empty_store_refuses_and_names_the_command(keyless):
    with pytest.raises(ChainUnavailable) as exc:
        get_chain("NIFTY")
    assert "shunkan fetch fo" in str(exc.value)
    assert any(t.startswith("EOD:") for t in exc.value.source_trail)
    assert keyless == []


def test_a_session_without_the_symbol_refuses_with_the_date(store):
    udiff(store, D)
    with pytest.raises(DataError, match="20-Nov-2026.*BANKNIFTY"):
        eod_chain("BANKNIFTY")


def test_on_replays_a_stored_session_and_refuses_one_not_stored(keyless, store):
    udiff(store, PREV, und=25700.0)
    udiff(store, D)
    c = get_chain("NIFTY", on=PREV)
    assert c.session == PREV and c.spot == 25700.0
    assert c.source == "NSE F&O bhavcopy close, 19-Nov-2026"
    with pytest.raises(ChainUnavailable, match="18-Nov-2026.*shunkan fetch fo --since 2026-11-18"):
        get_chain("NIFTY", on=date(2026, 11, 18))
    assert keyless == []


def test_a_legacy_session_takes_spot_from_the_stored_index_bar_or_refuses(store):
    legacy(store)
    with pytest.raises(DataError, match="no underlying price"):
        eod_chain("NIFTY", on=date(2024, 6, 4))
    index_bar(store, date(2024, 6, 4), 21884.5)
    c = eod_chain("NIFTY", on=date(2024, 6, 4))
    assert c.spot == 21884.5 and c.lot_size is None
    assert np.isnan(c.call_volume).all()


def test_an_end_of_day_chain_is_never_written_to_the_chain_store(keyless, store):
    from shunkan.store import ChainStore

    udiff(store, D)
    get_chain("NIFTY")
    assert ChainStore(root=store).snapshots_today("NIFTY") is None
    assert not (store / "chains").exists()


def test_pcr_by_volume_is_unknown_when_volume_is(store):
    from shunkan.derivatives.chain import analyze_chain

    legacy(store)
    index_bar(store, date(2024, 6, 4), 22050.0)
    a = analyze_chain(eod_chain("NIFTY", on=date(2024, 6, 4)))
    assert math.isnan(a.pcr_volume) and a.unusual == []


class _Bars(SyntheticProvider):
    def history(self, symbol, period="1y", interval="1d"):
        import pandas as pd

        idx = pd.bdate_range(end="2026-11-27", periods=260)
        close = 25000 + 10 * np.sin(np.arange(260) / 3.0) + np.arange(260)
        return pd.DataFrame({"open": close, "high": close + 40, "low": close - 40,
                             "close": close, "volume": 1_000}, index=idx)


@pytest.fixture
def api(keyless, store, monkeypatch):
    from fastapi.testclient import TestClient

    import shunkan.server.api as server_api

    udiff(store, PREV, und=25700.0)
    udiff(store, D)
    monkeypatch.setattr(server_api, "get_provider", lambda: _Bars())
    with TestClient(server_api.create_app(plugins=[])) as c:
        yield c


VIEWS = ["/api/chain/NIFTY", "/api/payoff/NIFTY?strategy=iron_condor",
         "/api/viz/greeks/NIFTY", "/api/viz/sabr/NIFTY", "/api/viz/heston/NIFTY",
         "/api/viz/surface/NIFTY", "/api/iv/NIFTY"]


@pytest.mark.parametrize("url", VIEWS)
def test_every_refused_view_now_serves_the_end_of_day_chain_and_never_says_live(api, url):
    r = api.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "NSE F&O bhavcopy close, 20-Nov-2026"
    assert body["basis"] == "eod"
    assert "live" not in json.dumps(body).lower()


def test_the_chain_endpoint_replays_a_date_and_uses_the_files_own_oi_change(api):
    r = api.get("/api/chain/NIFTY?on=2026-11-19&strikes=0").json()
    assert r["source"] == "NSE F&O bhavcopy close, 19-Nov-2026"
    assert r["spot"] == 25700.0 and r["straddle_today"] == []
    assert r["rows"][0]["put"]["oi_change"] == -2 * LOT
    assert r["delta_oi_basis"] == "NSE F&O bhavcopy, change from the previous session"
    assert api.get("/api/chain/NIFTY?on=19-11-2026").status_code == 400


def test_the_chain_endpoint_refuses_an_empty_store_naming_the_command(keyless):
    from fastapi.testclient import TestClient

    from shunkan.server import create_app

    with TestClient(create_app()) as c:
        r = c.get("/api/chain/NIFTY")
    assert r.status_code == 502
    assert "shunkan fetch fo" in r.json()["detail"]["error"]


def _cli(monkeypatch, *argv):
    import io

    from rich.console import Console

    from shunkan import cli

    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=300))
    return cli.main(list(argv)), buf.getvalue()


def test_cli_chain_and_payoff_say_end_of_day_with_the_date(keyless, store, monkeypatch):
    udiff(store, D)
    code, out = _cli(monkeypatch, "chain", "NIFTY")
    assert code == 0
    assert "NSE F&O bhavcopy close, 20-Nov-2026 · end of day, not live" in " ".join(out.split())
    code, out = _cli(monkeypatch, "payoff", "NIFTY", "short_straddle")
    assert code == 0 and "NSE F&O bhavcopy close, 20-Nov-2026 · end of day, not live" in " ".join(out.split())
    code, out = _cli(monkeypatch, "chain", "NIFTY", "--on", "2026-11-20")
    assert code == 0 and "20-Nov-2026" in out
    assert "nan" not in out.lower()


def test_cli_live_opts_in_to_the_public_chain(keyless, store, monkeypatch):
    udiff(store, D)
    calls = []
    monkeypatch.setattr(nse, "fetch_nse_chain", _live_stand_in(calls))
    monkeypatch.delenv("SHUNKAN_LIVE_CHAIN", raising=False)
    code, out = _cli(monkeypatch, "chain", "NIFTY")
    assert code == 0 and calls == []
    code, out = _cli(monkeypatch, "chain", "NIFTY", "--live")
    assert code == 0 and calls == [("NIFTY", None)] and "end of day" not in out


def test_a_leg_on_a_contract_that_did_not_trade_is_refused_naming_strike_and_session(
        keyless, store, monkeypatch):
    udiff(store, D)
    code, out = _cli(monkeypatch, "payoff", "NIFTY", "+25500CE")
    out = " ".join(out.split())
    assert code != 0 and "₹+0" not in out and "@ 0.00" not in out
    assert "25500 CE" in out and "20-Nov-2026" in out


def test_the_payoff_route_refuses_a_leg_without_a_close(api):
    r = api.get("/api/payoff/NIFTY?legs=%2B25500CE")
    assert r.status_code == 400
    assert "25500 CE" in r.json()["detail"] and "20-Nov-2026" in r.json()["detail"]


def test_an_end_of_day_leg_without_an_iv_is_refused_not_given_a_default(store):
    from shunkan.derivatives import parse_custom_legs

    udiff(store, D)
    c = eod_chain("NIFTY")
    c.call_iv = np.where(c.strikes == 25800, np.nan, c.call_iv)
    with pytest.raises(ValueError, match="25800 CE.*implied vol.*20-Nov-2026"):
        parse_custom_legs(c, ["+25800CE"])


def test_a_close_the_iv_solver_refuses_stays_without_an_iv(keyless, store, monkeypatch):
    from fastapi.testclient import TestClient

    import shunkan.server.api as server_api
    from shunkan.derivatives import analyze_chain

    udiff(store, D, closes={(W1, 26100, "PE"): 300.0}, basis=-60.0)
    c = eod_chain("NIFTY")
    i = list(c.strikes).index(26100.0)
    assert c.put_ltp[i] == 300.0 and math.isnan(c.put_iv[i])
    analyze_chain(c)
    assert math.isnan(c.put_iv[i])
    monkeypatch.setattr(server_api, "get_provider", lambda: _Bars())
    with TestClient(server_api.create_app(plugins=[])) as api:
        body = api.get("/api/chain/NIFTY?strikes=0").json()
    row = next(r for r in body["rows"] if r["strike"] == 26100)
    assert row["put"]["iv"] is None and row["put"]["ltp"] == 300.0
    assert body["prov"]["atm_iv"]["method"] == (
        "IVs solved from the bhavcopy close via Black-76 on the put-call-parity forward (fo_iv)")


def test_a_live_leg_with_a_published_iv_but_no_traded_premium_is_refused(store):
    from shunkan.derivatives import build_strategy, parse_custom_legs

    udiff(store, D)
    c = eod_chain("NIFTY")
    c.session = None
    atm = c.strikes == 25800
    c.call_ltp, c.call_iv = np.where(atm, 0.0, c.call_ltp), np.where(atm, 0.12, c.call_iv)
    with pytest.raises(ValueError, match="25800 CE has no traded premium"):
        parse_custom_legs(c, ["+25800CE"])
    with pytest.raises(ValueError, match="25800 CE has no traded premium"):
        build_strategy(c, "long_straddle")


def test_an_end_of_day_payoff_with_an_untraded_atm_is_refused_naming_strike_and_session(store):
    from shunkan.derivatives import build_strategy

    udiff(store, D)
    c = eod_chain("NIFTY")
    atm = c.strikes == 25800
    c.call_ltp, c.put_ltp, c.call_iv, c.put_iv = (
        np.where(atm, np.nan, a) for a in (c.call_ltp, c.put_ltp, c.call_iv, c.put_iv))
    with pytest.raises(ValueError, match="ATM strike 25800 has no implied vol.*20-Nov-2026"):
        build_strategy(c, "iron_condor")


@pytest.mark.parametrize("zero", [False, True])
def test_the_book_does_not_mark_an_untraded_option_at_zero(keyless, store, tmp_path, monkeypatch,
                                                           zero):
    from fastapi.testclient import TestClient

    from shunkan.server import create_app

    monkeypatch.setattr("shunkan.portfolio.portfolio.PORTFOLIO_FILE", tmp_path / "book.json")
    udiff(store, D)
    if zero:
        real = chains.get_chain

        def zeroed(*a, **k):
            c = real(*a, **k)
            c.call_ltp = np.nan_to_num(c.call_ltp, nan=0.0)
            return c

        monkeypatch.setattr(chains, "get_chain", zeroed)
    with TestClient(create_app()) as c:
        r = c.post("/api/portfolio/trade", json={
            "side": "buy", "symbol": "NIFTY", "kind": "CE", "expiry": f"{W1}",
            "strike": 25500, "quantity": LOT, "price": 10.0})
        assert r.status_code == 200, r.text
        book = c.get("/api/portfolio").json()
    pos = next(p for p in book["positions"] if p["kind"] == "CE")
    assert pos["last"] is None and pos["market_value"] is None
    assert book["risk"]["complete"] is False


def test_iv_takes_no_session_replay(keyless, monkeypatch):
    with pytest.raises(SystemExit):
        _cli(monkeypatch, "iv", "NIFTY", "--on", "2024-06-04")


def test_vol_on_an_end_of_day_chain_reads_history_only_up_to_its_session(store, prices):
    import pandas as pd

    from shunkan.derivatives import analyze_vol

    udiff(store, D)
    hist = prices.set_axis(pd.bdate_range(end="2026-11-27", periods=len(prices)))
    r = analyze_vol(eod_chain("NIFTY"), hist)
    cut = analyze_vol(eod_chain("NIFTY"), hist[hist.index <= pd.Timestamp(D)])
    assert r.rv_cc_21 == cut.rv_cc_21 and r.rv_percentile == cut.rv_percentile
    with pytest.raises(ValueError, match="ends 19-Nov-2026.*20-Nov-2026"):
        analyze_vol(eod_chain("NIFTY"), hist[hist.index <= pd.Timestamp(PREV)])


def test_cli_payoff_runs_on_a_hypothetical_spot_and_iv_with_no_chain(keyless, monkeypatch):
    code, out = _cli(monkeypatch, "payoff", "NIFTY", "short_straddle",
                     "--spot", "25800", "--iv", "12", "--days", "7")
    assert code == 0, out
    assert "hypothetical: spot 25,800.00, IV 12.0%, 7 days to expiry" in out
    assert "25,800" in out and keyless == []


def test_cli_payoff_wants_spot_and_iv_together(keyless, monkeypatch):
    code, out = _cli(monkeypatch, "payoff", "NIFTY", "short_straddle", "--spot", "25800")
    assert code != 0 and "--spot and --iv" in out


def test_the_brief_names_an_end_of_day_chain_as_no_live_chain(store):
    from shunkan.server.api import _chain_fallback_reason

    udiff(store, D)
    c = eod_chain("NIFTY")
    c.source_trail = ["Kite: no broker connected"]
    assert _chain_fallback_reason(c, None) == "no live chain: Kite: no broker connected"


def test_the_web_terminal_follows_the_basis_and_replays_a_date():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "src/shunkan/server/static/app.js").read_text()
    for live in ("BS MODEL AT LIVE SPOT/IV", "v₀ FROM LIVE ATM IV", "NO LIVE OPTION CHAIN",
                 "anchored to the live chain"):
        assert live not in js
    assert "NOT LIVE" in js and "on=${on}" in js and r"/^@\d{4}-\d{2}-\d{2}$/" in js
    for view in ('$("#iv-go").onclick', "/api/viz/greeks/", "/api/viz/heston/",
                 "/api/payoff/${sym}?strategy"):
        body = js[js.index(view):][:3200]
        assert '.basis === "eod"' in body and "NOT LIVE" in body, view
        assert ".source" in body, view


async def test_the_tui_iv_panel_names_the_end_of_day_source(keyless, store, monkeypatch, tmp_path):
    from shunkan.portfolio import Portfolio
    from shunkan.ui import panels_india
    from shunkan.ui.app import ShunkanApp
    from textual.widgets import Input, Static

    udiff(store, D, untraded=(25800, "CE"))
    app = ShunkanApp(provider=_Bars(), portfolio=Portfolio(cash=1.0, path=tmp_path / "pf.json"))
    async with app.run_test(size=(160, 50)) as pilot:
        for cmd in ("iv NIFTY", "oc NIFTY"):
            box = app.query_one("#command-input", Input)
            box.focus()
            box.value = cmd
            await pilot.press("enter")
            await pilot.pause(1.0)
        iv = str(app.query_one("#iv-metrics-body", Static).render())
        oc = str(app.query_one("#chain-analytics", Static).render())
    assert "NSE F&O bhavcopy close, 20-Nov-2026 · end of day, not live" in iv
    assert "NSE F&O bhavcopy close, 20-Nov-2026" in oc and "calls untraded" in oc


def test_sabr_on_an_end_of_day_chain_fits_the_ivs_fo_iv_solved_on_its_forward(store):
    from shunkan.derivatives.sabr import calibrate_chain

    udiff(store, D, closes={(W1, 25800, "PE"): 30.0}, basis=-60.0)
    c = eod_chain("NIFTY")
    t = 4 / 365
    assert c.forward == pytest.approx(25800.6 / math.exp(-R * t) - 60.0, abs=0.5)
    fit = calibrate_chain(c)
    assert fit.forward == c.forward
    otm = np.where(c.strikes >= c.forward, c.call_iv, c.put_iv)
    ok = np.isfinite(otm)
    np.testing.assert_array_equal(fit.strikes, c.strikes[ok])
    np.testing.assert_allclose(fit.market_iv, otm[ok])
    np.testing.assert_allclose(fit.market_iv, 0.12, atol=1e-6)


def _brief_at(api, monkeypatch, when):
    monkeypatch.setattr("shunkan.markets.now_ist", lambda: when)
    d = api.get("/api/brief/NIFTY").json()
    return d, [v for v in d["votes"] if v["name"] == "positioning"]


def test_the_brief_dates_an_end_of_day_positioning_vote(api, monkeypatch):
    d, pos = _brief_at(api, monkeypatch, datetime(2026, 11, 23, 10, 0, tzinfo=IST))
    assert len(pos) == 1 and pos[0]["flag"] == "end of day 20-Nov-2026 bhavcopy, not live"
    assert d["vol"]["band_1d"] is not None


def test_the_brief_refuses_a_positioning_vote_from_a_stale_session(api, monkeypatch):
    d, pos = _brief_at(api, monkeypatch, datetime(2026, 11, 26, 10, 0, tzinfo=IST))
    assert pos == [] and "vol" not in d
    assert "20-Nov-2026" in d["positioning"]["error"] and "25-Nov-2026" in d["positioning"]["error"]


def test_the_brief_casts_no_positioning_vote_when_the_vol_block_fails(api, monkeypatch):
    def broken(*a, **k):
        raise ValueError("vol refused")

    monkeypatch.setattr("shunkan.derivatives.ivx.analyze_vol", broken)
    d, pos = _brief_at(api, monkeypatch, datetime(2026, 11, 23, 10, 0, tzinfo=IST))
    assert pos == [] and d["positioning"] == {"error": "vol refused"}


def test_cli_says_why_a_requested_live_chain_was_not_used(keyless, store, monkeypatch):
    udiff(store, D)

    def blocked(symbol, expiry=None):
        raise DataError("NSE API blocked or unavailable: breaker open until 18:30 IST")

    monkeypatch.setattr(nse, "fetch_nse_chain", blocked)
    for cmd in ("chain", "iv"):
        chains._resolve.cache.clear()
        code, out = _cli(monkeypatch, cmd, "NIFTY", "--live")
        assert code == 0
        assert ("live chain not used: NSE: NSE API blocked or unavailable: breaker open until "
                "18:30 IST") in out, cmd
    chains._resolve.cache.clear()
    assert "live chain not used" not in _cli(monkeypatch, "chain", "NIFTY")[1]
