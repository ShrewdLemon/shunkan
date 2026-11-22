"""Option-chain resolution — real sources only, or an honest refusal.

Order: broker (Zerodha Kite) → the NSE public chain, only when the caller opts
in (live=True or SHUNKAN_LIVE_CHAIN=1) → the last stored NSE F&O bhavcopy
session → nothing. The bhavcopy chain is the exchange's own close, labelled with its
session date and never stored as a snapshot. There is no synthetic fallback:
when no source answers, get_chain raises ChainUnavailable carrying the trail
of what was tried. A simulated chain exists only in offline/demo mode
(SHUNKAN_OFFLINE=1), and it is marked `is_model` so nothing downstream can
mistake it for observation.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time

import numpy as np
import pandas as pd

from shunkan.data.memcache import ttl_cache
from shunkan.data.provider import DataError, is_offline
from shunkan.derivatives.chain import OptionChain
from shunkan.derivatives.synthetic import synthetic_chain


def _capture(chain: OptionChain) -> OptionChain:
    """Persist real chains to the local store (synthetic/model are refused
    by the store itself). Capture rides the 60s TTL cache, so at most one
    snapshot per minute per symbol."""
    try:
        from shunkan.store import ChainStore

        ChainStore().snapshot(chain)
    except Exception:
        pass  # capture must never break the live path
    return chain


class ChainUnavailable(DataError):
    """No real option chain could be sourced.

    Subclasses DataError so every existing handler keeps catching it, and
    carries the trail so callers can show exactly which sources were tried
    and why each one failed.
    """

    def __init__(self, symbol: str, trail: list[str]) -> None:
        self.symbol = symbol
        self.source_trail = list(trail)
        super().__init__(
            f"No option chain for {symbol} — "
            + ("; ".join(trail) if trail else "no source was reachable")
        )


EOD_SOURCE = "NSE F&O bhavcopy close"


def eod_chain(symbol: str, expiry: date | None = None, on: date | None = None,
              root=None) -> OptionChain:
    """The chain at the close of the last stored F&O bhavcopy session, or of `on`."""
    from shunkan.data import fo_bhav, fo_iv, index_bars
    from shunkan.derivatives import black76
    from shunkan.markets import IST

    sym = symbol.upper()
    if on is None:
        days = fo_bhav.sessions(root=root)
        if not days:
            raise DataError("no F&O bhavcopy stored; run `shunkan fetch fo`")
        day = days[-1]
    elif fo_bhav.path_for(on, root) is None:
        raise DataError(f"no F&O bhavcopy stored for {on:%d-%b-%Y}; "
                        f"`shunkan fetch fo --since {on}` fetches it and every session after")
    else:
        day = on
    label = f"{day:%d-%b-%Y}"
    rows = fo_bhav.load(day, symbols=[sym], kinds=list(fo_iv.OPTIONS), root=root)
    rows = rows[rows["right"].isin(("CE", "PE")) & (rows["strike"] > 0)]
    ends = fo_iv._ends(rows)
    rows, ends = rows[ends > pd.Timestamp(day)], ends[ends > pd.Timestamp(day)]
    if rows.empty:
        raise DataError(f"the {label} F&O bhavcopy has no {sym} options expiring after that day")
    expiries = sorted({e.date() for e in rows["expiry"]})
    if expiry is not None and expiry not in expiries:
        raise DataError(f"the {label} F&O bhavcopy lists no {sym} expiry {expiry:%d-%b-%Y}")
    pick = expiry or expiries[0]
    mine = (rows["expiry"] == pd.Timestamp(pick)).to_numpy()
    leg, end = rows[mine], ends[mine].min()

    spot = leg["underlying"].dropna()
    if len(spot):
        spot = float(spot.median())
    else:
        try:
            spot = index_bars.bar(day, sym, root)["close"]
        except DataError as exc:
            raise DataError(f"no underlying price for {sym} on {label}: the bhavcopy carries none "
                            f"and {exc}") from exc

    iv = fo_iv.load(day, symbols=[sym], root=root, greeks=False)
    iv = iv[iv["expiry"] == pd.Timestamp(pick)]
    fwd = iv["forward"].dropna()
    iv = iv[iv["code"] == black76.OK]
    strikes = np.array(sorted(leg["strike"].unique()), dtype=np.float64)
    lots = leg["lot"].dropna()
    lot = int(lots.mode().iloc[0]) if len(lots) else None

    def side(right, frame, col, fill):
        s = frame[frame["right"] == right].groupby("strike")[col].last()
        return s.reindex(strikes, fill_value=fill).to_numpy(dtype=np.float64)

    def priced(right):
        traded = leg[leg["contracts"] > 0]
        return side(right, traded, "close", np.nan)

    def volume(right):
        units = leg.assign(units=leg["contracts"] * leg["lot"])
        return side(right, units, "units", np.nan)

    return OptionChain(
        symbol=sym,
        spot=spot,
        expiry=pick,
        t_years=(end.date() - day).days / 365.0,
        strikes=strikes,
        call_ltp=priced("CE"),
        call_oi=side("CE", leg, "oi", 0.0),
        call_oi_change=side("CE", leg, "oi_change", 0.0),
        call_volume=volume("CE"),
        call_iv=side("CE", iv, "iv", np.nan),
        put_ltp=priced("PE"),
        put_oi=side("PE", leg, "oi", 0.0),
        put_oi_change=side("PE", leg, "oi_change", 0.0),
        put_volume=volume("PE"),
        put_iv=side("PE", iv, "iv", np.nan),
        source=f"{EOD_SOURCE}, {label}",
        is_model=False,
        lot_size=lot,
        lot_size_source=f"NSE F&O bhavcopy {label}" if lot else
        f"the {label} bhavcopy names no contract lot",
        as_of=datetime.combine(day, time(15, 30), IST),
        session=day,
        expiries=expiries,
        forward=float(fwd.iloc[0]) if len(fwd) else None,
    )


def live_opted_in() -> bool:
    return os.environ.get("SHUNKAN_LIVE_CHAIN", "").strip() in {"1", "true", "yes"}


@ttl_cache(ttl=60.0, max_items=32)
def _resolve(symbol: str, expiry: date | None = None,
             on: date | None = None, live: bool = False) -> OptionChain | ChainUnavailable:
    """Resolve a chain, or the failure that explains why there isn't one.

    The failure is returned rather than raised so it rides the same TTL
    cache: a broker refusal gets re-probed once a minute, not once per panel.
    """
    sym = symbol.upper()
    trail: list[str] = []

    # Offline/demo is the one place a simulated book is legitimate. It is
    # marked is_model, so the store refuses it and every derived number that
    # would otherwise inherit a real label is withheld instead.
    if is_offline() and on is None:
        chain = synthetic_chain(sym, expiry=expiry)
        chain.source_trail = ["offline mode (SHUNKAN_OFFLINE=1)"]
        return chain

    # 1. Broker (exchange-grade, real-time) when Zerodha is connected.
    try:
        from shunkan.data.brokers import KiteProvider, get_broker
        from shunkan.data.kite_fno import kite_option_chain

        broker = get_broker() if on is None else None
        if isinstance(broker, KiteProvider):
            return _capture(kite_option_chain(broker, sym, expiry))
        if on is None:
            trail.append("Kite: no broker connected")
    except DataError as exc:
        # A silent fallback is a lie of omission — name the reason.
        if "403" in str(exc):
            trail.append("Kite: 403 on /quote — daily access token expired; "
                         "run `shunkan connect zerodha` (Kite invalidates "
                         "tokens each morning)")
        else:
            trail.append(f"Kite: {str(exc)[:120]}")

    # 2. NSE public API (free, ~1 min delayed, bot-blocked on some networks),
    #    asked only on the caller's explicit opt-in.
    if live and on is None:
        try:
            from shunkan.data.kite_fno import cached_lot_size
            from shunkan.data.nse import fetch_nse_chain

            chain = _capture(fetch_nse_chain(sym, expiry))
            # NSE's chain payload carries no contract lot; the NFO instruments
            # dump does, and it needs no broker. Without it we show a dash
            # rather than multiply every rupee figure by a guess.
            if chain.lot_size is None:
                chain.lot_size, chain.lot_size_source = cached_lot_size(sym, chain.expiry)
            chain.source_trail = trail
            return chain
        except DataError as exc:
            trail.append(f"NSE: {str(exc)[:120]}")

    # 3. The exchange's own close from the last stored bhavcopy session.
    try:
        chain = eod_chain(sym, expiry, on)
        chain.source_trail = trail
        return chain
    except DataError as exc:
        trail.append(f"EOD: {str(exc)[:160]}")
    if not live and on is None:
        trail.append("NSE public chain not asked: pass --live or set SHUNKAN_LIVE_CHAIN=1")

    # 4. There is no step 4. A simulated book here would put fabricated
    #    positioning behind PCR, max pain, the OI walls, ΔOI and every vote
    #    that reads them — wearing exactly the same UI as the real thing.
    return ChainUnavailable(sym, trail)


def get_chain(symbol: str, expiry: date | None = None, on: date | None = None,
              live: bool = False) -> OptionChain:
    """The real chain, or a raise that names every source that failed.

    `on` replays that stored bhavcopy session instead of asking the broker.
    `live` (or SHUNKAN_LIVE_CHAIN=1) asks the NSE public chain after the broker."""
    live = live or live_opted_in()
    result = (_resolve(symbol, expiry, on, True) if live
              else _resolve(symbol, expiry) if on is None else _resolve(symbol, expiry, on))
    if isinstance(result, ChainUnavailable):
        # Raise a fresh instance — re-raising the cached one would grow its
        # traceback on every call for the life of the cache entry.
        raise ChainUnavailable(result.symbol, result.source_trail)
    return result
