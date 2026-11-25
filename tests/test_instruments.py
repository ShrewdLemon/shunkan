import json

import pytest

from shunkan import markets as mk
from shunkan.markets import (default_symbols, home_market, instrument_ids, normalize_symbol,
                             resolve, set_home_market)

TABLE = [
    # typed, home, id, yahoo, currency, periods, peer
    ("RELIANCE", "NSE", "NSE:RELIANCE", "RELIANCE.NS", "INR", 252, "NSE:NIFTY"),
    ("RELIANCE.NS", "US", "NSE:RELIANCE", "RELIANCE.NS", "INR", 252, "NSE:NIFTY"),
    ("BSE:RELIANCE", "NSE", "BSE:RELIANCE", "RELIANCE.BO", "INR", 252, "BSE:SENSEX"),
    ("NIFTY", "US", "NSE:NIFTY", "^NSEI", "INR", 252, "NSE:BANKNIFTY"),
    ("^NSEI", "NSE", "NSE:NIFTY", "^NSEI", "INR", 252, "NSE:BANKNIFTY"),
    ("nifty 50", "NSE", "NSE:NIFTY", "^NSEI", "INR", 252, "NSE:BANKNIFTY"),
    ("^NSEBANK", "NSE", "NSE:BANKNIFTY", "^NSEBANK", "INR", 252, "NSE:NIFTY"),
    ("AAPL", "US", "US:AAPL", "AAPL", "USD", 252, "US:^GSPC"),
    ("US:AAPL", "NSE", "US:AAPL", "AAPL", "USD", 252, "US:^GSPC"),
    ("US:INFY", "NSE", "US:INFY", "INFY", "USD", 252, "US:^GSPC"),
    ("INFY", "NSE", "NSE:INFY", "INFY.NS", "INR", 252, "NSE:NIFTY"),
    ("^GSPC", "NSE", "US:^GSPC", "^GSPC", "USD", 252, "US:^IXIC"),
    ("BTC-USD", "NSE", "CRYPTO:BTC-USD", "BTC-USD", "USD", 365, "CRYPTO:ETH-USD"),
    ("CRYPTO:ETH", "NSE", "CRYPTO:ETH-USD", "ETH-USD", "USD", 365, "CRYPTO:BTC-USD"),
    ("GC=F", "NSE", "FUT:GC", "GC=F", "USD", 252, "FUT:SI"),
    ("FUT:CL", "NSE", "FUT:CL", "CL=F", "USD", 252, "FUT:BZ"),
    ("EURUSD=X", "NSE", "FX:EURUSD", "EURUSD=X", "USD", 260, "FX:GBPUSD"),
    ("FX:EURUSD", "US", "FX:EURUSD", "EURUSD=X", "USD", 260, "FX:GBPUSD"),
    ("USDINR", "NSE", "FX:USDINR", "INR=X", "INR", 260, "FX:EURUSD"),
    ("INR=X", "NSE", "FX:USDINR", "INR=X", "INR", 260, "FX:EURUSD"),
    ("BAJAJ-AUTO", "NSE", "NSE:BAJAJ-AUTO", "BAJAJ-AUTO.NS", "INR", 252, "NSE:NIFTY"),
    ("BRK-B", "NSE", "US:BRK-B", "BRK-B", "USD", 252, "US:^GSPC"),
    ("VOD.L", "NSE", "LSE:VOD", "VOD.L", "GBp", 252, "LSE:^FTSE"),
    ("^N225", "NSE", "JPX:^N225", "^N225", "JPY", 252, "HKEX:^HSI"),
    ("SENSEX", "US", "BSE:SENSEX", "^BSESN", "INR", 252, "NSE:NIFTY"),
]


@pytest.mark.parametrize("typed,home,iid,yahoo,ccy,ppy,peer", TABLE)
def test_resolution_table(typed, home, iid, yahoo, ccy, ppy, peer):
    i = resolve(typed, home=home)
    assert (i.id, i.yahoo, i.currency, i.periods_per_year, i.peer) == (iid, yahoo, ccy, ppy, peer)
    assert resolve(i.id, home="US").id == resolve(i.id, home="NSE").id == iid
    assert resolve(i.label(home), home=home).id == iid


def test_reliance_and_reliance_ns_are_one_instrument():
    a, b = resolve("RELIANCE", home="NSE"), resolve("RELIANCE.NS", home="NSE")
    assert a == b and {"RELIANCE", "RELIANCE.NS"} <= set(a.aliases)
    assert a.label("NSE") == "RELIANCE" and a.label("US") in ("RELIANCE.NS", "NSE:RELIANCE")


def test_bare_spellings_belong_to_india_in_the_store():
    """Before markets existed a bare name was read India-first, so an old bare
    file is NSE data: a US instrument never claims it."""
    assert "AAPL" not in resolve("US:AAPL").aliases
    assert "AAPL" in resolve("NSE:AAPL").aliases
    assert "^GSPC" in resolve("US:^GSPC").aliases
    assert {"NIFTY", "NIFTY50", "^NSEI"} <= set(resolve("NIFTY").aliases)
    assert "VIX" in resolve("NSE:INDIAVIX").aliases and resolve("VIX", home="US").id == "US:^VIX"


def test_old_ledger_keys_count_for_every_instrument_they_could_have_been():
    assert instrument_ids("NIFTY") == instrument_ids("^NSEI") == {"NSE:NIFTY"}
    assert instrument_ids("AAPL") == {"NSE:AAPL", "US:AAPL"}
    assert instrument_ids("US:AAPL") == {"US:AAPL"}
    assert instrument_ids("BTC-USD") == {"CRYPTO:BTC-USD"}


def test_qualified_syntax_and_errors():
    assert resolve("nse:infy").id == "NSE:INFY" and resolve("NSE:INFY.NS").id == "NSE:INFY"
    assert resolve("NSE:^NSEI").id == "NSE:NIFTY"
    assert resolve("FX:INR").id == "FX:USDINR"
    assert resolve("NFO:NIFTY").yahoo is None and resolve("NIFTY").tradable == "NFO:NIFTY"
    assert resolve("^GSPC").tradable == "US:SPY"
    assert resolve("AAPL", home="US").tradable == "US:AAPL"
    for bad in ("", "  ", "XX:FOO", "NSE:", ":"):
        with pytest.raises(ValueError):
            resolve(bad)


def test_home_market_setting(tmp_path, monkeypatch):
    monkeypatch.setattr("shunkan.config.APP_DIR", tmp_path)
    assert home_market() == "NSE"
    assert resolve("AAPL").id == "NSE:AAPL" and normalize_symbol("AAPL") == "AAPL.NS"
    assert default_symbols() == ["NIFTY", "BANKNIFTY"]
    (tmp_path / "settings.json").write_text(json.dumps({"theme": "dark"}))
    set_home_market("us")
    assert json.loads((tmp_path / "settings.json").read_text()) == {"theme": "dark",
                                                                    "home_market": "US"}
    assert home_market() == "US" and resolve("AAPL").id == "US:AAPL"
    assert normalize_symbol("AAPL") == "AAPL" and normalize_symbol("NIFTY") == "^NSEI"
    assert default_symbols() == ["^GSPC", "^IXIC"]
    set_home_market("CRYPTO")
    assert default_symbols() == ["BTC-USD", "ETH-USD"] and resolve("BTC").id == "CRYPTO:BTC-USD"
    with pytest.raises(ValueError):
        set_home_market("MARS")
    (tmp_path / "settings.json").write_text("{broken")
    assert home_market() == "NSE"


def test_normalize_symbol_unchanged_on_the_india_home():
    for typed, want in [("RELIANCE", "RELIANCE.NS"), ("NIFTY", "^NSEI"), ("SENSEX", "^BSESN"),
                        ("VIX", "^INDIAVIX"), ("USDINR", "INR=X"), ("^GSPC", "^GSPC"),
                        ("BTC-USD", "BTC-USD"), ("GC=F", "GC=F"), ("AAPL.MX", "AAPL.MX"),
                        ("BAJAJ-AUTO", "BAJAJ-AUTO.NS"), ("M&M", "M&M.NS"), ("BRK-B", "BRK-B"),
                        ("NIFTY100", "NIFTY100.NS"), ("FINNIFTY", "NIFTY_FIN_SERVICE.NS")]:
        assert mk.normalize_symbol(typed) == want, typed
    assert normalize_symbol("US:AAPL") == "AAPL" and normalize_symbol("CRYPTO:BTC") == "BTC-USD"


def test_legacy_names_match_what_older_versions_counted_under():
    from shunkan.markets import canonical_symbol, legacy_name

    for old in ("NIFTY", "^NSEI", "BANKNIFTY", "RELIANCE.NS", "^GSPC", "BTC-USD", "GC=F",
                "EURUSD=X", "INR=X", "RELIANCE.BO", "AAPL"):
        iid = resolve(old, home="NSE" if old != "AAPL" else "US").id
        assert legacy_name(iid) == canonical_symbol(old), old


def test_offline_bars_for_an_id_are_the_tickers_bars():
    from shunkan.data.provider import SyntheticProvider

    p = SyntheticProvider()
    assert p.history("NSE:NIFTY").equals(p.history("^NSEI"))
    assert p.history("US:AAPL").equals(p.history("AAPL"))


def _listing(listed, unknown=()):
    calls = []

    def listed_fn(iid):
        calls.append(iid)
        return None if iid in unknown else iid in listed
    return listed_fn, calls


FALLBACK = [
    # typed, home, ids the markets list, chosen id, probed in order
    ("AAPL", "NSE", {"US:AAPL"}, "US:AAPL", ["NSE:AAPL", "US:AAPL"]),
    ("INFY", "NSE", {"NSE:INFY", "US:INFY"}, "NSE:INFY", ["NSE:INFY"]),
    ("INFY", "US", {"NSE:INFY", "US:INFY"}, "US:INFY", ["US:INFY"]),
    ("RELIANCE", "NSE", {"NSE:RELIANCE"}, "NSE:RELIANCE", ["NSE:RELIANCE"]),
    ("RELIANCE", "US", {"NSE:RELIANCE"}, "NSE:RELIANCE", ["US:RELIANCE", "NSE:RELIANCE"]),
    ("BTC", "NSE", {"CRYPTO:BTC-USD"}, "CRYPTO:BTC-USD",
     ["NSE:BTC", "US:BTC", "CRYPTO:BTC-USD"]),
    ("EURUSD", "NSE", {"FX:EURUSD"}, "FX:EURUSD",
     ["NSE:EURUSD", "US:EURUSD", "CRYPTO:EURUSD-USD", "FX:EURUSD"]),
    ("GC", "US", {"FUT:GC"}, "FUT:GC", ["US:GC", "NSE:GC", "CRYPTO:GC-USD", "FUT:GC"]),
]


@pytest.mark.parametrize("typed,home,listed,iid,probed", FALLBACK)
def test_bare_symbol_falls_back_to_the_first_market_that_lists_it(typed, home, listed, iid,
                                                                   probed):
    fn, calls = _listing(listed)
    i = resolve(typed, home=home, listed=fn)
    assert i.id == iid and calls == probed
    assert i.note and typed in i.note and i.market in i.note
    assert i.to_dict(home)["resolved"] == i.note
    if iid.split(":")[0] != home:
        assert home in i.note and i.label(home) != typed
    assert resolve(i.label(home), home=home).id == iid


def test_marked_and_qualified_symbols_are_never_probed():
    for typed, iid in [("US:INFY", "US:INFY"), ("BTC-USD", "CRYPTO:BTC-USD"), ("GC=F", "FUT:GC"),
                       ("NIFTY", "NSE:NIFTY"), ("RELIANCE.NS", "NSE:RELIANCE"),
                       ("^GSPC", "US:^GSPC")]:
        fn, calls = _listing(set())
        i = resolve(typed, home="NSE", listed=fn)
        assert i.id == iid and calls == [] and i.note is None, typed


def test_unlisted_or_unchecked_bare_symbols_stay_on_the_home_market():
    fn, calls = _listing(set())
    i = resolve("ZZQX", home="NSE", listed=fn)
    assert i.id == "NSE:ZZQX" and calls == ["NSE:ZZQX", "US:ZZQX", "CRYPTO:ZZQX-USD"]
    assert "no market lists" in i.note and "NSE" in i.note
    fn, calls = _listing({"US:AAPL"}, unknown={"NSE:AAPL"})
    i = resolve("AAPL", home="NSE", listed=fn)
    assert i.id == "NSE:AAPL" and calls == ["NSE:AAPL"] and "could not check" in i.note
    assert resolve("AAPL", home="NSE").id == "NSE:AAPL" and resolve("AAPL").note is None


def test_fallback_order_is_fixed():
    assert mk.candidates("AAPL", "NSE") == ("NSE:AAPL", "US:AAPL", "CRYPTO:AAPL-USD")
    assert mk.candidates("GC", "NSE") == ("NSE:GC", "US:GC", "CRYPTO:GC-USD", "FUT:GC")
    assert mk.candidates("EUR", "US") == ("US:EUR", "NSE:EUR", "CRYPTO:EUR-USD", "FX:USDEUR",
                                          "FUT:EUR")
    assert mk.candidates("US:INFY", "NSE") == ("US:INFY",)


def test_home_note_names_another_market():
    fn, _ = _listing({"US:AAPL", "NSE:INFY"})
    assert "NSE:AAPL" in resolve("AAPL", home="US", listed=fn).note
    assert "US:INFY" in resolve("INFY", home="NSE", listed=fn).note
