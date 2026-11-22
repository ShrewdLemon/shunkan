"""Keyless and not offline: no synthetic tick, no number without a source.

A stranger with no broker opened OPT NIFTY and read NIFTY 16,524 under a
"TAPE — LIVE FEED" panel while the real close was 25,800.60. The random walk
belongs to SHUNKAN_OFFLINE=1 only; everywhere else the feed stays silent and
says why, and the option screen shows a dated close or a refusal.
"""

from __future__ import annotations

import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from shunkan.data import chains
from shunkan.data.provider import DataError

ROOT = Path(__file__).resolve().parents[1]
APP_JS = (ROOT / "src/shunkan/server/static/app.js").read_text()

LAST = pd.Timestamp("2026-11-20")
CLOSES = np.round(np.linspace(25000.0, 25800.60, 30), 2)


class _RealBars:
    """Stands in for Yahoo daily bars: fixed, known, no network."""

    def __init__(self, fail: str | None = None, end: pd.Timestamp = LAST) -> None:
        self.fail = fail
        self.end = end

    def history(self, symbol, period="1y", interval="1d"):
        if self.fail:
            raise DataError(self.fail)
        idx = pd.bdate_range(end=self.end, periods=len(CLOSES))
        return pd.DataFrame({"open": CLOSES - 10, "high": CLOSES + 50,
                             "low": CLOSES - 50, "close": CLOSES,
                             "volume": 1_000}, index=idx)

    def quotes(self, symbols):
        raise DataError("no quotes in this test")

    def quote(self, symbol):
        raise DataError("no quotes in this test")

    def news(self, symbol, limit=10):
        return []


def _blocked(*a, **k):
    raise DataError("NSE API blocked")


@pytest.fixture
def keyless(monkeypatch):
    from shunkan.stream.ticker import SyntheticTicker

    started = []
    orig = SyntheticTicker.start

    def spy(self, *a, **k):
        started.append(self)
        return orig(self, *a, **k)

    monkeypatch.delenv("SHUNKAN_OFFLINE", raising=False)
    monkeypatch.setattr("shunkan.data.brokers.get_broker", lambda: None)
    monkeypatch.setattr("shunkan.data.nse.fetch_nse_chain", _blocked)
    monkeypatch.setattr(SyntheticTicker, "start", spy)
    chains._resolve.cache.clear()
    yield started
    chains._resolve.cache.clear()


def _app(provider):
    import shunkan.server.api as api

    orig = api.get_provider
    api.get_provider = lambda: provider
    try:
        return api.create_app(plugins=[])
    finally:
        api.get_provider = orig


def test_keyless_socket_emits_no_tick_and_says_why(keyless):
    with TestClient(_app(_RealBars())) as c:
        with c.websocket_connect("/ws/ticks") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            assert hello["live"] is False
            assert hello["feed"] == "none"
            assert hello["reason"] == "no broker connected"
            ws.send_json({"op": "sub", "symbols": ["NIFTY"]})
            time.sleep(0.8)
            ws.send_json({"op": "ping"})
            while (msg := ws.receive_json())["type"] != "pong":
                assert msg["type"] != "ticks", msg
    assert keyless == [], "a synthetic ticker started without SHUNKAN_OFFLINE=1"


def test_every_read_of_the_option_screen_is_covered_here():
    body = APP_JS[APP_JS.index("function renderChain"):APP_JS.index("/* ---------- PAYOFF")]
    reads = set(re.findall(r'getJSON\([`"](/api/[a-z_]+/?)', body))
    assert reads == {"/api/eod/", "/api/chain/", "/api/iv/", "/api/portfolio"}


def test_option_screen_prices_come_from_a_real_source_or_refuse(keyless):
    with TestClient(_app(_RealBars())) as c:
        d = c.get("/api/eod/%5ENSEI").json()
        assert d["date"] == LAST.date().isoformat()
        assert d["close"] == pytest.approx(CLOSES[-1])
        assert d["prev_close"] == pytest.approx(CLOSES[-2])
        assert d["change_pct"] == pytest.approx(CLOSES[-1] / CLOSES[-2] - 1)
        real = set(CLOSES) | set(CLOSES - 10) | set(CLOSES + 50) | set(CLOSES - 50)
        for k in ("open", "high", "low", "close", "prev_close"):
            assert any(abs(d[k] - v) < 1e-6 for v in real), (k, d[k])
        assert d["source"] == "Yahoo daily close"
        for path in ("/api/chain/NIFTY", "/api/iv/NIFTY"):
            r = c.get(path)
            assert r.status_code == 502, (path, r.text[:200])
        p = c.get("/api/portfolio").json()
        assert p["positions"] == []


@pytest.mark.parametrize("hm, day", [((15, 31), "2026-11-20"), ((15, 59), "2026-11-20"),
                                     ((16, 0), "2026-11-23")])
def test_eod_counts_todays_bar_only_once_a_post_close_fetch_is_certain(keyless, monkeypatch, hm, day):
    from datetime import datetime

    from shunkan.markets import IST

    at = datetime(2026, 11, 23, *hm, tzinfo=IST)
    monkeypatch.setattr("shunkan.markets.now_ist", lambda when=None: at)
    with TestClient(_app(_RealBars(end=pd.Timestamp("2026-11-23")))) as c:
        d = c.get("/api/eod/%5ENSEI").json()
    assert d["date"] == day
    assert d["close"] == pytest.approx(CLOSES[-1] if day == "2026-11-23" else CLOSES[-2])


def test_eod_refuses_with_the_reason_when_there_is_no_close(keyless):
    with TestClient(_app(_RealBars(fail="Yahoo unreachable"))) as c:
        r = c.get("/api/eod/%5ENSEI")
        assert r.status_code == 502
        assert "Yahoo unreachable" in r.json()["detail"]


def test_no_broker_builds_a_silent_feed(keyless):
    from shunkan.stream.factory import build_feed
    from shunkan.stream.ticker import SyntheticTicker

    feed = build_feed(["RELIANCE", "NIFTY"])
    assert not isinstance(feed.ticker, SyntheticTicker)
    assert (feed.live, feed.kind, feed.reason) == (False, "none", "no broker connected")
    assert feed.tokens == [] and feed.resolve("NIFTY") is None
    got = []
    feed.ticker.start(feed.tokens, got.extend)
    feed.ticker.subscribe([1])
    time.sleep(0.5)
    feed.ticker.stop()
    assert got == []


def test_kite_without_instruments_is_silent_and_names_the_failure(keyless, monkeypatch):
    from shunkan.data.brokers import KiteProvider
    from shunkan.stream.factory import build_feed
    from shunkan.stream.ticker import SyntheticTicker

    monkeypatch.setattr("shunkan.data.brokers.get_broker",
                        lambda: object.__new__(KiteProvider))

    def down(*a, **k):
        raise DataError("instruments dump down")

    monkeypatch.setattr("shunkan.data.kite_fno.load_instruments", down)
    feed = build_feed(["RELIANCE"])
    assert not isinstance(feed.ticker, SyntheticTicker)
    assert feed.kind == "none" and "instruments dump down" in feed.reason


def test_offline_keeps_the_labelled_demo_feed():
    from shunkan.stream.factory import build_feed
    from shunkan.stream.ticker import SyntheticTicker

    feed = build_feed(["X"])
    assert isinstance(feed.ticker, SyntheticTicker)
    assert feed.kind == "demo" and feed.live is False


def test_screens_name_what_the_data_is():
    assert "TAPE — LIVE FEED" not in APP_JS
    ui = APP_JS[APP_JS.index("const FEED_UI"):APP_JS.index("function paintFeed")]
    assert 'label: "DEMO FEED"' in ui
    assert 'NONE:' in ui and 'label: "EOD"' in ui
    assert "delayed" not in APP_JS.lower()
    fs = APP_JS[APP_JS.index("function feedState"):APP_JS.index("const FEED_UI")]
    assert '"none"' in fs and '"NONE"' in fs
    hello = APP_JS[APP_JS.index('msg.type === "hello"'):APP_JS.index('msg.type === "subs"')]
    assert "msg.feed" in hello and "msg.reason" in hello


def test_silent_ticker_threads_nothing():
    from shunkan.stream.ticker import SilentTicker

    before = threading.active_count()
    t = SilentTicker()
    t.start([1, 2], lambda ticks: None)
    assert threading.active_count() == before
    t.stop()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_chip_dates_the_close_band_subtracts_and_no_feed_never_subscribes():
    out = subprocess.run(["node", str(ROOT / "tests/eod_chip_test.js")], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr


def test_hello_on_a_silent_feed_fetches_the_dated_close_for_the_chip():
    hello = APP_JS[APP_JS.index('msg.type === "hello"'):APP_JS.index('msg.type === "subs"')]
    assert "paintEodChip()" in hello
    body = APP_JS[APP_JS.index("async function paintEodChip"):]
    body = body[:body.index("\n}\n")]
    assert "/api/eod/" in body and "d.source" in body and "d.date" in body
    subs = APP_JS[APP_JS.index('msg.type === "subs"'):APP_JS.index('msg.type === "error"')]
    assert "feedClaim" not in subs


def test_keyless_feed_with_no_network_streams_zero_ticks(keyless, monkeypatch):
    from shunkan.stream.factory import build_feed

    dials = []

    def no_net(self, *a, **k):
        dials.append(a)
        raise OSError("network disabled in this test")

    monkeypatch.setattr(socket.socket, "connect", no_net)
    monkeypatch.setattr(socket.socket, "connect_ex", no_net)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: no_net(None, *a))
    feed = build_feed(["NIFTY", "BANKNIFTY", "RELIANCE"])
    got = []
    feed.ticker.start(feed.tokens, got.extend, mode="quote")
    feed.ticker.subscribe([256265, 260105])
    time.sleep(1.0)
    feed.ticker.stop()
    assert got == [] and keyless == [] and dials == []
    assert (feed.live, feed.kind) == (False, "none")


def test_tui_says_eod_without_a_broker(monkeypatch, tmp_path):
    from shunkan.data.provider import BrokerFirstProvider
    from shunkan.portfolio import Portfolio
    from shunkan.ui.app import ShunkanApp

    monkeypatch.delenv("SHUNKAN_OFFLINE", raising=False)
    pf = Portfolio(cash=1.0, path=tmp_path / "pf.json")
    keyless = ShunkanApp(provider=_RealBars(), portfolio=pf).sub_title
    assert " · EOD · " in keyless and "LIVE" not in keyless
    broker = ShunkanApp(provider=BrokerFirstProvider(object(), _RealBars()), portfolio=pf).sub_title
    assert " · LIVE · " in broker
    monkeypatch.setenv("SHUNKAN_OFFLINE", "1")
    assert " · OFFLINE · " in ShunkanApp(provider=_RealBars(), portfolio=pf).sub_title


def test_quote_as_of_is_optional_and_end_of_day_quotes_carry_their_session():
    from shunkan.data.provider import Quote, SyntheticProvider
    from shunkan.server.api import _quote_dict

    assert Quote("X", 1.0, 0.0, 0.0, 0, 1.0).as_of is None
    p = SyntheticProvider()
    q = p.quote("TEST")
    assert q.as_of == p.history("TEST", period="3mo").index[-1].date()
    assert _quote_dict(q)["as_of"] == q.as_of.isoformat()
    assert _quote_dict(Quote("X", 1.0, 0.0, 0.0, 0, 1.0))["as_of"] is None


def test_live_ticks_carry_the_previous_close_the_band_subtracts():
    from shunkan.stream.bus import TickBus
    from shunkan.stream.factory import Feed
    from shunkan.stream.parser import Tick
    from shunkan.stream.ticker import SilentTicker

    class _Loop:
        def call_soon_threadsafe(self, f, *a):
            f(*a)

    bus = TickBus(Feed(ticker=SilentTicker(), tokens=[1], names={1: "NIFTY"}, live=True), _Loop())
    c = bus.add_client()
    bus.subscribe(c, ["NIFTY"])
    bus.dispatch([Tick(token=1, ltp=25800.60, mode="quote", close=25500.00)])
    row = c.queue.get_nowait()["data"][0]
    assert row["prev_close"] == 25500.00 and row["ltp"] - row["prev_close"] == pytest.approx(300.60)


def test_tui_help_promises_no_ticks_without_a_broker():
    from shunkan.ui.panels import HELP_TEXT

    tape = HELP_TEXT[HELP_TEXT.index("  tape "):HELP_TEXT.index("  alert NIFTY")]
    assert "random-walk" not in tape
    assert "no ticks without a broker" in " ".join(tape.split())
