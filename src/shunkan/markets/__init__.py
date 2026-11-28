"""Market metadata: instruments across markets, symbol normalization and
IST trading sessions.

One instrument has one id (`NSE:RELIANCE`, `US:AAPL`, `CRYPTO:BTC-USD`):
the key the trial ledger counts under, the store reads under and the Lab's
board groups by, whichever spelling was typed. A bare symbol belongs to the
home market (APP_DIR/settings.json, India unless changed); a qualified one
(`US:INFY`) or one with a market's own marker (`^GSPC`, `GC=F`, `.NS`)
belongs where it says. Before markets existed a bare symbol was read
India-first, so old bare keys and files are read as Indian.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from functools import lru_cache
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Friendly name -> Yahoo ticker for Indian indices and macro instruments.
INDEX_ALIASES: dict[str, str] = {
    "NIFTY": "^NSEI",
    "NIFTY50": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
    "MIDCPNIFTY": "NIFTY_MIDCAP_100.NS",
    "SENSEX": "^BSESN",
    "INDIAVIX": "^INDIAVIX",
    "VIX": "^INDIAVIX",
    "USDINR": "INR=X",
}

_CANON: dict[str, str] = {}
for _name, _ticker in INDEX_ALIASES.items():
    _CANON.setdefault(_ticker, _name)
    _CANON[_name] = _CANON[_ticker]
_CANON |= {"NIFTY 50": "NIFTY", "NIFTY BANK": "BANKNIFTY", "BANK NIFTY": "BANKNIFTY"}


def canonical_symbol(symbol: str) -> str:
    """One name per instrument for counting: ^NSEI, NIFTY50 and NIFTY are one
    index, RELIANCE.NS and RELIANCE one stock. Data lookups still resolve
    through INDEX_ALIASES; this is only the key trials are counted under."""
    s = str(symbol).strip().upper()
    if s in _CANON:
        return _CANON[s]
    return s[:-3] if s.endswith(".NS") and len(s) > 3 else s


# Pulse board: what a derivatives trader glances at before anything else.
INDIA_PULSE: list[tuple[str, str]] = [
    ("NIFTY 50", "^NSEI"),
    ("BANK NIFTY", "^NSEBANK"),
    ("SENSEX", "^BSESN"),
    ("INDIA VIX", "^INDIAVIX"),
    ("USD/INR", "INR=X"),
]

GLOBAL_PULSE: list[tuple[str, str]] = [
    ("S&P 500", "^GSPC"),
    ("NASDAQ", "^IXIC"),
    ("DOW", "^DJI"),
    ("FTSE 100", "^FTSE"),
    ("DAX", "^GDAXI"),
    ("NIKKEI 225", "^N225"),
    ("HANG SENG", "^HSI"),
    ("BRENT", "BZ=F"),
    ("GOLD", "GC=F"),
    ("US 10Y", "^TNX"),
]

DEFAULT_INDIA_WATCHLIST = [
    "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS",
    "SBIN", "BHARTIARTL", "LT", "BAJFINANCE", "NIFTY", "BANKNIFTY",
]

# NSE F&O index underlyings (for option-chain commands).
FNO_INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}

FRONT_FUTURE_SUFFIX = "FUT"


def front_future_name(code: str) -> str:
    """The name the live feed streams an underlying's front future under, and
    so its tick-store folder (NIFTY -> NIFTYFUT): one mapping, never guessed."""
    return f"{str(code).upper()}{FRONT_FUTURE_SUFFIX}"


# NSE listings whose official symbol contains a hyphen — these must NOT be
# treated as explicit tickers (BTC-USD, BRK-B) or they lose their .NS suffix.
NSE_HYPHENATED = {"BAJAJ-AUTO", "NAM-INDIA", "MCDOWELL-N", "GMRP&UI"}


def normalize_symbol(symbol: str) -> str:
    """Map a typed symbol to its Yahoo Finance ticker, bare names by the home
    market. A string no market reads falls back to the India-first rule."""
    try:
        yahoo = resolve(symbol).yahoo
    except ValueError:
        yahoo = None
    return yahoo or _india_first(symbol)


def _india_first(symbol: str) -> str:
    sym = symbol.strip().upper()
    if sym in INDEX_ALIASES:
        return INDEX_ALIASES[sym]
    if sym in NSE_HYPHENATED:
        return f"{sym}.NS"
    # Explicit tickers pass through: ^GSPC, RELIANCE.NS, INR=X, BTC-USD, GC=F
    if any(ch in sym for ch in (".", "^", "=", "-")):
        return sym
    return f"{sym}.NS"


def denormalize_symbol(ticker: str) -> str:
    """Friendly display name for a normalized ticker."""
    for name, t in INDEX_ALIASES.items():
        if t == ticker:
            return name
    return ticker.removesuffix(".NS")


# ---------------------------------------------------------------------------
# Instruments: one id per instrument, any market
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Market:
    code: str
    name: str
    currency: str | None
    periods_per_year: int  # bars a year: exchanges trade ~252 days, crypto 365, FX ~260
    suffix: str | None  # Yahoo suffix of a listing; None when the market has no listing form
    flagship: str  # the id the Lab suggests first when this is home


MARKETS: dict[str, Market] = {m.code: m for m in (
    Market("NSE", "India, NSE", "INR", 252, ".NS", "NSE:NIFTY"),
    Market("BSE", "India, BSE", "INR", 252, ".BO", "BSE:SENSEX"),
    Market("NFO", "India, NSE futures and options", "INR", 252, None, "NFO:NIFTY"),
    Market("BFO", "India, BSE futures and options", "INR", 252, None, "BFO:SENSEX"),
    Market("US", "United States", "USD", 252, "", "US:^GSPC"),
    Market("CRYPTO", "Crypto", "USD", 365, None, "CRYPTO:BTC-USD"),
    Market("FX", "Currencies", None, 260, None, "FX:EURUSD"),
    Market("FUT", "Futures", "USD", 252, None, "FUT:GC"),
    Market("LSE", "London", "GBp", 252, ".L", "LSE:^FTSE"),
    Market("XETRA", "Frankfurt", "EUR", 252, ".DE", "XETRA:^GDAXI"),
    Market("JPX", "Tokyo", "JPY", 252, ".T", "JPX:^N225"),
    Market("HKEX", "Hong Kong", "HKD", 252, ".HK", "HKEX:^HSI"),
    Market("TSX", "Toronto", "CAD", 252, ".TO", "TSX:^GSPTSE"),
    Market("ASX", "Sydney", "AUD", 252, ".AX", "ASX:^AXJO"),
    Market("SGX", "Singapore", "SGD", 252, ".SI", "SGX:^STI"),
    Market("GLOBAL", "Other Yahoo tickers", None, 252, None, "US:^GSPC"),
)}
HOME_MARKETS = tuple(k for k in MARKETS if k not in ("NFO", "BFO", "GLOBAL"))
DEFAULT_HOME = "NSE"
# Where a bare symbol the home market does not list is looked for next, in order.
FALLBACK = ("US", "NSE", "CRYPTO", "FX", "FUT")
CRYPTO_QUOTES = {"USD", "USDT", "USDC", "EUR", "GBP", "INR", "JPY", "AUD", "CAD", "BTC", "ETH"}

# id, Yahoo ticker, names that mean it from any home market, kind, peer, tradable
_KNOWN = (
    ("NSE:NIFTY", "^NSEI", ("NIFTY", "NIFTY50", "NIFTY 50"), "index", "NSE:BANKNIFTY", "NFO:NIFTY"),
    ("NSE:BANKNIFTY", "^NSEBANK", ("BANKNIFTY", "NIFTY BANK", "BANK NIFTY"), "index", "NSE:NIFTY",
     "NFO:BANKNIFTY"),
    ("NSE:FINNIFTY", "NIFTY_FIN_SERVICE.NS", ("FINNIFTY",), "index", "NSE:NIFTY", "NFO:FINNIFTY"),
    ("NSE:MIDCPNIFTY", "NIFTY_MIDCAP_100.NS", ("MIDCPNIFTY",), "index", "NSE:NIFTY",
     "NFO:MIDCPNIFTY"),
    ("NSE:INDIAVIX", "^INDIAVIX", ("INDIAVIX", "INDIA VIX", "VIX"), "index", "NSE:NIFTY", None),
    ("BSE:SENSEX", "^BSESN", ("SENSEX",), "index", "NSE:NIFTY", "BFO:SENSEX"),
    ("FX:USDINR", "INR=X", ("USDINR", "USD/INR", "USDINR=X"), "fx", "FX:EURUSD", "FX:USDINR"),
    ("US:^GSPC", "^GSPC", (), "index", "US:^IXIC", "US:SPY"),
    ("US:^IXIC", "^IXIC", (), "index", "US:^GSPC", "US:QQQ"),
    ("US:^NDX", "^NDX", (), "index", "US:^GSPC", "US:QQQ"),
    ("US:^DJI", "^DJI", (), "index", "US:^GSPC", "US:DIA"),
    ("US:^RUT", "^RUT", (), "index", "US:^GSPC", "US:IWM"),
    ("US:^VIX", "^VIX", (), "index", "US:^GSPC", None),
    ("US:^TNX", "^TNX", (), "rate", "US:^GSPC", None),
    ("LSE:^FTSE", "^FTSE", (), "index", "XETRA:^GDAXI", None),
    ("XETRA:^GDAXI", "^GDAXI", (), "index", "LSE:^FTSE", None),
    ("JPX:^N225", "^N225", (), "index", "HKEX:^HSI", None),
    ("HKEX:^HSI", "^HSI", (), "index", "JPX:^N225", None),
    ("TSX:^GSPTSE", "^GSPTSE", (), "index", "US:^GSPC", None),
    ("ASX:^AXJO", "^AXJO", (), "index", "JPX:^N225", None),
    ("SGX:^STI", "^STI", (), "index", "HKEX:^HSI", None),
)
_BY_ID = {k[0]: k for k in _KNOWN}
_NAMES: dict[str, str] = {}
for _k in _KNOWN:
    for _n in (_k[1], *_k[2]):
        _NAMES.setdefault(_n, _k[0])
# A bare name that means a different instrument at home than India-first.
_HOME_NAMES = {"US": {"VIX": "US:^VIX"}}
_PEERS = {"CRYPTO:BTC-USD": "CRYPTO:ETH-USD", "FX:EURUSD": "FX:GBPUSD",
          "FUT:GC": "FUT:SI", "FUT:SI": "FUT:GC", "FUT:CL": "FUT:BZ", "FUT:BZ": "FUT:CL",
          "FUT:ES": "FUT:NQ", "FUT:NQ": "FUT:ES", "NFO:NIFTY": "NFO:BANKNIFTY"}
_MARKET_PEER = {"NSE": "NSE:NIFTY", "BSE": "BSE:SENSEX", "NFO": "NFO:NIFTY", "BFO": "BFO:SENSEX",
                "US": "US:^GSPC", "CRYPTO": "CRYPTO:BTC-USD", "FX": "FX:EURUSD", "FUT": "FUT:GC",
                "GLOBAL": "US:^GSPC"}


@dataclass(frozen=True)
class Instrument:
    """One tradable or quoted thing. `aliases` are the spellings older
    versions stored or counted it under; `peer` is the cross-check the Lab
    suggests; `tradable` is what one would trade to hold the series (an
    index's future or ETF, else itself, None when nothing does)."""
    id: str
    market: str
    code: str
    yahoo: str | None
    aliases: tuple[str, ...]
    currency: str | None
    periods_per_year: int
    peer: str | None
    tradable: str | None
    kind: str
    note: str | None = field(default=None, compare=False)

    def label(self, home: str | None = None) -> str:
        """The shortest spelling that reads back as this instrument from `home`."""
        home = _home(home)
        for c in (self.code, self.yahoo):
            if c and _parse(c, home) == self.id:
                return c
        return self.id

    def to_dict(self, home: str | None = None) -> dict:
        return {"id": self.id, "label": self.label(home), "market": self.market,
                "market_name": MARKETS[self.market].name, "code": self.code, "yahoo": self.yahoo,
                "currency": self.currency, "periods_per_year": self.periods_per_year,
                "peer": self.peer, "peer_label": label(self.peer, home) if self.peer else None,
                "tradable": self.tradable, "kind": self.kind, "aliases": list(self.aliases),
                "resolved": self.note}


def _settings_path():
    from shunkan import config

    return config.APP_DIR / "settings.json"


_SETTINGS_SEEN: dict = {}


def _settings() -> dict:
    """APP_DIR/settings.json, re-read only when it changes: normalize_symbol
    asks for the home market on every quote."""
    p = _settings_path()
    try:
        st = p.stat()
        stamp = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _SETTINGS_SEEN.get("stamp") != stamp:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _SETTINGS_SEEN.update(stamp=stamp, data=data if isinstance(data, dict) else {})
    return dict(_SETTINGS_SEEN["data"])


def home_market() -> str:
    """The market a bare symbol belongs to. India unless the setting says otherwise."""
    code = str(_settings().get("home_market", DEFAULT_HOME)).upper()
    return code if code in HOME_MARKETS else DEFAULT_HOME


def set_home_market(code: str) -> str:
    code = str(code).strip().upper()
    if code not in HOME_MARKETS:
        raise ValueError(f"home market {code!r}: one of {', '.join(HOME_MARKETS)}")
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({**_settings(), "home_market": code}), encoding="utf-8")
    tmp.replace(p)
    return code


def _home(home: str | None) -> str:
    return home_market() if home is None else str(home).upper()


def _fx(code: str) -> str:
    code = code.removesuffix("=X").replace("/", "")
    return "USD" + code if len(code) == 3 else code


def _qualify(market: str, code: str) -> str:
    code = code.strip()
    if not code:
        raise ValueError(f"{market}: no symbol after the colon")
    if f"{market}:{code}" in _BY_ID:
        return f"{market}:{code}"
    known = _NAMES.get(code)
    if known and known.split(":", 1)[0] == market:
        return known
    sfx = MARKETS[market].suffix
    if sfx:
        code = code.removesuffix(sfx)
    elif market == "CRYPTO" and "-" not in code:
        code += "-USD"
    elif market == "FX":
        code = _fx(code)
    elif market == "FUT":
        code = code.removesuffix("=F")
    return f"{market}:{code}"


def _clean(symbol: str) -> str:
    s = " ".join(str(symbol).strip().upper().split())
    if not s or s == ":":
        raise ValueError("empty symbol")
    return s


def _parse(symbol: str, home: str) -> str:
    """The id a spelling names from `home`, without building the instrument."""
    s = _clean(symbol)
    return _marked(s, home) or _qualify(home if home in HOME_MARKETS else DEFAULT_HOME, s)


def _marked(s: str, home: str) -> str | None:
    """The id a spelling names by its own syntax or a known name; None for a
    bare ticker, which only the home market's setting places."""
    if ":" in s:
        market, code = s.split(":", 1)
        if market not in MARKETS:
            raise ValueError(f"unknown market {market!r}: one of {', '.join(MARKETS)}")
        return _qualify(market, code)
    if s in _HOME_NAMES.get(home, {}):
        return _HOME_NAMES[home][s]
    if s in _NAMES:
        return _NAMES[s]
    for m in MARKETS.values():
        if m.suffix and s.endswith(m.suffix) and len(s) > len(m.suffix):
            return _qualify(m.code, s)
    if s.endswith("=X"):
        return _qualify("FX", s)
    if s.endswith("=F"):
        return _qualify("FUT", s)
    if s.startswith("^"):
        return f"GLOBAL:{s}"
    if s in NSE_HYPHENATED:
        return f"NSE:{s}"
    if "-" in s:
        return f"CRYPTO:{s}" if s.rsplit("-", 1)[1] in CRYPTO_QUOTES else f"US:{s}"
    if "." in s:
        return f"GLOBAL:{s}"
    return None


def _could_be(market: str, code: str) -> bool:
    """Whether a bare code has the shape of a Yahoo ticker in a non-listing
    market: BTC as BTC-USD, EURUSD as EURUSD=X, GC as GC=F."""
    if market == "CRYPTO":
        return code.isalnum() and 2 <= len(code) <= 10
    if market == "FX":
        return code.isalpha() and len(code) in (3, 6)
    if market == "FUT":
        return code.isalpha() and len(code) <= 3
    return MARKETS[market].suffix is not None


def candidates(symbol: str, home: str | None = None) -> tuple[str, ...]:
    """The ids a typed symbol may name, in the order they are tried: one for
    a qualified, marked or known symbol; for a bare ticker the home market
    first, then FALLBACK where the ticker fits the market's syntax."""
    home = _home(home)
    s = _clean(symbol)
    one = _marked(s, home)
    if one:
        return (one,)
    home = home if home in HOME_MARKETS else DEFAULT_HOME
    order = (home, *(m for m in FALLBACK if m != home and _could_be(m, s)))
    return tuple(dict.fromkeys(_qualify(m, s) for m in order))


@lru_cache(maxsize=4096)
def _build(iid: str) -> Instrument:
    market, code = iid.split(":", 1)
    m = MARKETS[market]
    if iid in _BY_ID:
        _, yahoo, names, kind, peer, tradable = _BY_ID[iid]
    else:
        names, tradable = (), iid
        if market in ("NFO", "BFO"):
            yahoo, kind = None, "future"
        elif market == "CRYPTO":
            yahoo, kind = code, "crypto"
        elif market == "FX":
            yahoo, kind = (code[3:] if code.startswith("USD") else code) + "=X", "fx"
        elif market == "FUT":
            yahoo, kind = code + "=F", "future"
        elif market == "GLOBAL":
            yahoo, kind = code, "index" if code.startswith("^") else "listing"
            tradable = None if code.startswith("^") else iid
        else:
            yahoo, kind = code + (m.suffix or ""), "equity"
        peer = _PEERS.get(iid) or _MARKET_PEER.get(market) or m.flagship
        if peer == iid:
            peer = _BY_ID[peer][4] if peer in _BY_ID else None
    currency = m.currency
    if market == "CRYPTO":
        currency = code.rsplit("-", 1)[1] if "-" in code else "USD"
    elif market == "FX":
        currency = code[3:] or None
    elif kind == "rate":
        currency = None
    cands = (code, yahoo, *names, *((f"USD{code[3:]}=X",) if market == "FX" else ()))
    aliases = tuple(dict.fromkeys(c for c in cands if c and c != iid and _legacy(c) == iid))
    return Instrument(iid, market, code, yahoo, aliases, currency, m.periods_per_year, peer,
                      tradable, kind)


def _legacy(spelling: str) -> str | None:
    try:
        return _parse(spelling, DEFAULT_HOME)
    except ValueError:
        return None


def resolve(symbol: str, home: str | None = None, listed=None) -> Instrument:
    """The instrument a typed symbol names: qualified (`US:INFY`), marked
    (`^GSPC`, `GC=F`, `RELIANCE.NS`), a known name (`NIFTY`), or bare, which
    belongs to the home market.

    With `listed(id) -> True | False | None` (the store or a provider asked
    whether a market lists the instrument), a bare ticker the home market
    does not list goes to the first market in FALLBACK that does: a bare AAPL
    on the India home is US:AAPL. A name both list (INFY) stays at home. A
    check that fails (None) stops the search at home rather than guess.
    `note` says which market was chosen and why; it is None when nothing
    was looked up."""
    home = _home(home)
    ids = candidates(symbol, home)
    first = _build(ids[0])
    if listed is None or len(ids) == 1:
        return first
    s, at = _clean(symbol), ids[0].split(":", 1)[0]
    for iid in ids:
        ok = listed(iid)
        m = iid.split(":", 1)[0]
        if ok is None:
            return replace(first, note=f"{s}: could not check whether {m} lists it; read on the "
                                       f"home market, {at} ({first.id})")
        if ok and iid == ids[0]:
            alt = next(x for x in FALLBACK if x != at)
            return replace(first, note=f"{s}: listed on the home market, {at} ({iid}); name "
                                       f"another market as {alt}:{s}")
        if ok:
            skipped = [x.split(":", 1)[0] for x in ids[:ids.index(iid)]]
            verb = "does" if len(skipped) == 1 else "do"
            return replace(_build(iid), note=f"{s}: {', '.join(skipped)} {verb} not list it; {m} "
                                             f"does, so it reads as {iid}")
    tried = ", ".join(x.split(":", 1)[0] for x in ids)
    return replace(first, note=f"{s}: no market lists it (checked {tried}); read on the home "
                               f"market, {at} ({first.id})")


def label(iid: str, home: str | None = None) -> str:
    return resolve(iid).label(home)


@lru_cache(maxsize=4096)
def instrument_ids(key: str) -> frozenset[str]:
    """Every instrument a stored key may stand for. A qualified key is one
    instrument. An old bare key was written India-first, with a raw-ticker
    fallback when the Indian listing had no data, so it counts for both
    readings: a count is never dropped, and a count kept twice only makes a
    deflated Sharpe stricter."""
    try:
        return frozenset({_parse(key, DEFAULT_HOME), _parse(key, "US")})
    except ValueError:
        return frozenset({str(key).strip().upper()})


def instrument_id(key: str) -> str:
    """The one id a stored or typed key is filed under: qualified as written,
    bare India-first as older versions wrote it."""
    try:
        return _parse(key, DEFAULT_HOME)
    except ValueError:
        return str(key).strip().upper()


def legacy_name(iid: str) -> str:
    """The name older versions filed this instrument under, so a configuration
    written into a trial fingerprint before markets existed is still the same
    configuration: NSE:NIFTY was NIFTY, US:^GSPC was ^GSPC, US:AAPL was AAPL."""
    inst = resolve(iid)
    name = inst.label(DEFAULT_HOME)
    if ":" in name and inst.id in instrument_ids(inst.code):
        name = inst.code
    return canonical_symbol(name)


def default_symbols(home: str | None = None) -> list[str]:
    """The home market's flagship and its peer: what the Lab runs when nobody says."""
    home = _home(home)
    first = resolve(MARKETS[home].flagship)
    return [first.label(home), label(first.peer, home)] if first.peer else [first.label(home)]


@dataclass
class SessionInfo:
    phase: str  # one of PHASES
    is_open: bool
    description: str


# IST cash-session phases. F&O hours match the cash market.
PHASES = (
    "pre_open",      # 09:00–09:15 auction
    "opening",       # 09:15–10:00 high-vol discovery
    "midday",        # 10:00–14:30
    "closing",       # 14:30–15:30 MIS square-off pressure
    "post_market",   # 15:30–18:00
    "overnight",     # everything else
)


def session_phase(when: datetime | None = None) -> SessionInfo:
    """Classify a moment into an IST market-session phase."""
    now = (when or datetime.now(tz=IST)).astimezone(IST)
    t = now.time()
    weekday = now.weekday() < 5  # Mon-Fri; exchange holidays not modeled

    def info(phase: str, is_open: bool, desc: str) -> SessionInfo:
        return SessionInfo(phase=phase, is_open=is_open, description=desc)

    if not weekday:
        return info("overnight", False, "Weekend — next session Monday 09:15 IST")
    if time(9, 0) <= t < time(9, 15):
        return info("pre_open", False, "Pre-open auction — gap forming")
    if time(9, 15) <= t < time(10, 0):
        return info("opening", True, "Opening hour — highest volatility window")
    if time(10, 0) <= t < time(14, 30):
        return info("midday", True, "Midday session")
    if time(14, 30) <= t < time(15, 15):
        return info("closing", True, "Closing hour — intraday square-off flows")
    if time(15, 15) <= t < time(15, 35):
        # CAS, live since 2026-08-03: F&O-listed cash names leave continuous
        # trading at 15:15 and their close is discovered by call auction to
        # ~15:35. Derivatives keep trading right through it.
        return info("auction", True, "Closing auction (CAS) — F&O cash names in "
                                     "auction; derivatives trade to 15:40")
    if time(15, 35) <= t < time(15, 40):
        return info("closing_deriv", True, "Derivatives-only tail — F&O reacts "
                                           "to the auction close")
    if time(15, 40) <= t < time(18, 0):
        return info("post_market", False, "Post-market — news lands on tomorrow's open")
    return info("overnight", False, "Overnight — global cues set tomorrow's gap")


# ---------------------------------------------------------------------------
# Expiry clock — NSE F&O contracts stop trading at the 15:30 IST cash close.
# Every option price in the app dates itself from here, so there is exactly
# one clock and it is never the host machine's.
# ---------------------------------------------------------------------------

# Since 2026-08-03 (CAS): derivatives trade to 15:40; F&O cash names close by
# auction ~15:35; non-F&O cash still 15:30. Options date themselves from the
# DERIVATIVES close, which is the clock that matters for anything with theta.
MARKET_CLOSE = time(15, 40)
CASH_CLOSE = time(15, 30)
CAS_WINDOW = (time(15, 15), time(15, 35))
SECONDS_PER_YEAR = 365.0 * 24 * 3600  # calendar years — NSE's own IV convention

# Floor on time to expiry. Under ~1s the IV solve reads the last residual
# premium as volatility and pins to implied_vol()'s 5.0 clamp — a fabricated
# 500% that renders as real — and ATM gamma/theta (both scaling as 1/sqrt(T))
# blow up with it. Five minutes keeps the last session's numbers sane and
# only ever binds after 15:25 on expiry day.
MIN_TTE_SECONDS = 300.0


def now_ist(when: datetime | None = None) -> datetime:
    """IST-aware 'now'. Pass tz-aware datetimes; naive ones read as host-local."""
    return (when or datetime.now(tz=IST)).astimezone(IST)


def today_ist(when: datetime | None = None) -> date:
    """The current trading date in IST, whatever timezone the host runs in."""
    return now_ist(when).date()


def expiry_close(expiry: date) -> datetime:
    """The 15:30 IST moment a contract expiring on `expiry` settles."""
    return datetime.combine(expiry, MARKET_CLOSE, tzinfo=IST)


def is_expired(expiry: date, when: datetime | None = None) -> bool:
    """True once that expiry's 15:30 IST bell has rung — the contract is dead.

    Callers must consult this before rendering: `time_to_expiry_years` floors
    at MIN_TTE_SECONDS to keep the Black-Scholes solve finite, so on its own
    it would report a settled contract as having five minutes of life left.
    """
    return now_ist(when) >= expiry_close(expiry)


def time_to_expiry_years(expiry: date, when: datetime | None = None) -> float:
    """Years to the 15:30 IST expiry close, floored at MIN_TTE_SECONDS.

    Calendar time, not trading time: seconds tick overnight and across
    weekends exactly as they do intraday, which is the convention the quoted
    IVs use. Trading holidays are deliberately not modeled — they shift T by
    well under the bid-ask spread's worth of vega, and a wrong holiday list
    would be a worse error than none.

    The floor keeps the solve finite; it does not mean the contract is alive.
    Pair with `is_expired` at every render site.
    """
    seconds = (expiry_close(expiry) - now_ist(when)).total_seconds()
    return max(seconds, MIN_TTE_SECONDS) / SECONDS_PER_YEAR


# ---------------------------------------------------------------------------
# World exchange sessions — the session globe's data source.
# Regular cash hours only; lunch breaks modeled where they exist (Tokyo,
# Hong Kong). Exchange holidays are not modeled, and the UI says so.
# ---------------------------------------------------------------------------

@dataclass
class Exchange:
    code: str
    city: str
    lat: float
    lon: float
    tz: str
    windows: tuple[tuple[time, time], ...]  # local open/close pairs


EXCHANGES: tuple[Exchange, ...] = (
    Exchange("NSE", "Mumbai", 19.07, 72.88, "Asia/Kolkata",
             ((time(9, 15), time(15, 40)),)),  # incl. CAS + derivatives tail
    Exchange("LSE", "London", 51.51, -0.09, "Europe/London",
             ((time(8, 0), time(16, 30)),)),
    Exchange("NYSE", "New York", 40.71, -74.01, "America/New_York",
             ((time(9, 30), time(16, 0)),)),
    Exchange("XETRA", "Frankfurt", 50.11, 8.68, "Europe/Berlin",
             ((time(9, 0), time(17, 30)),)),
    Exchange("TSE", "Tokyo", 35.68, 139.70, "Asia/Tokyo",
             ((time(9, 0), time(11, 30)), (time(12, 30), time(15, 0)))),
    Exchange("HKEX", "Hong Kong", 22.28, 114.16, "Asia/Hong_Kong",
             ((time(9, 30), time(12, 0)), (time(13, 0), time(16, 0)))),
    Exchange("SGX", "Singapore", 1.35, 103.82, "Asia/Singapore",
             ((time(9, 0), time(17, 0)),)),
    Exchange("ASX", "Sydney", -33.87, 151.21, "Australia/Sydney",
             ((time(10, 0), time(16, 0)),)),
)


def world_sessions(when: datetime | None = None) -> list[dict]:
    """Open/closed state for every tracked exchange at `when` (UTC-aware).

    Pure timezone math via zoneinfo — DST handled by the tz database.
    """
    now_utc = when or datetime.now(tz=ZoneInfo("UTC"))
    out = []
    for ex in EXCHANGES:
        local = now_utc.astimezone(ZoneInfo(ex.tz))
        weekday = local.weekday() < 5
        t = local.time()
        in_window = any(a <= t < b for a, b in ex.windows)
        is_open = weekday and in_window
        lunch = (weekday and len(ex.windows) == 2
                 and ex.windows[0][1] <= t < ex.windows[1][0])
        out.append({
            "code": ex.code, "city": ex.city, "lat": ex.lat, "lon": ex.lon,
            "open": is_open,
            "state": "open" if is_open else ("lunch" if lunch else "closed"),
            "local_time": local.strftime("%H:%M"),
            "local_day": local.strftime("%a"),
            "hours": " · ".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in ex.windows),
            # Today's windows as UTC decimal hours, for the 24h timeline.
            # Computed through zoneinfo on TODAY's local date, so DST shifts
            # land on the right day instead of being a fixed offset.
            "utc_windows": [
                [round(local.replace(hour=a.hour, minute=a.minute, second=0)
                       .astimezone(ZoneInfo("UTC")).hour
                       + local.replace(hour=a.hour, minute=a.minute, second=0)
                       .astimezone(ZoneInfo("UTC")).minute / 60.0, 2),
                 round(local.replace(hour=b.hour, minute=b.minute, second=0)
                       .astimezone(ZoneInfo("UTC")).hour
                       + local.replace(hour=b.hour, minute=b.minute, second=0)
                       .astimezone(ZoneInfo("UTC")).minute / 60.0, 2)]
                for a, b in ex.windows
            ],
        })
    return out
