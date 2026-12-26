"""The Indian F&O cost stack, in rupees.

The backtester charged a flat commission rate, which is roughly the right shape
for equities and badly wrong for options. Two things dominate here and neither
scales the way a percentage does:

Brokerage is FLAT per executed order, so a four-legged structure pays eight
fixed charges regardless of size. On one lot that is a rounding error on a
Rs 4,488 credit; measured, it is 4.77% of it. At fifty lots the same eight
charges are 0.64%. This is why "the strategy works, just size down" is usually
backwards in Indian options.

STT on options is charged on the SELL side on premium, but on EXERCISED long
options it is charged on INTRINSIC value at a much higher rate. That is the
line that destroys people: an ITM long option allowed to expire is taxed on
its settlement value, not on the few rupees of premium it cost.

Rates are declared as dated data, not buried in arithmetic, because they change
and a stale rate is a silently wrong backtest. `schedule_on(day)` returns the
set in force on a trade date. STT on options rose from 1 April 2026 (NSE's STT
table: sale 0.10% -> 0.15% of premium, exercise 0.125% -> 0.15% of intrinsic).
From 1 March 2026 NSE moved its IPFT levy into the transaction charge with the
total unchanged at Rs 3,553 per crore of premium (NSE/FA/73061).

`strict=True` charges 1 July 2020 to 30 September 2024 from `DATED`, where every
rate names the document that set it, and refuses earlier days. NSE's charge
before October 2024 was a monthly slab per member; the schedule uses the slab
for Rs 3-100 Cr of monthly premium. The default lookup charges those days at
the October 2024 rates, as it always has.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime

@dataclass(frozen=True)
class Schedule:
    """One period's published rates.

    Brokerage is FLAT per executed order on F&O. Not "Rs 20 or 0.03%, whichever
    is lower" — that is the EQUITY INTRADAY rule, and applying it here quietly
    turns a Rs 20 charge into Rs 1.17 on a one-lot leg. Understating cost is the
    same class of error as fabricating a price: it makes an unprofitable
    strategy look fine.
    """
    stt_sell_premium: float           # sell side only
    stt_exercise_intrinsic: float     # on exercised longs
    exchange_txn_premium: float       # NSE, on premium turnover
    ipft_premium: float               # NSE IPFT levy, on premium turnover
    brokerage_per_order: float = 20.0
    sebi_turnover: float = 0.000001   # Rs 10 per crore
    stamp_duty_buy: float = 0.00003   # 0.003% of premium, buy side only
    gst: float = 0.18                 # on brokerage + exchange + IPFT + SEBI
    cites: dict[str, str] = field(default_factory=dict, compare=False)


_SEBI_2019 = ("SEBI/L.A.D.-N.R.O./G.N./2019/03 (NSE/FA/40632): Rs 10 per crore from 1-Apr-2019; "
              "the half fee of SEBI/LAD-NRO/GN/2020/011 ended 31-Mar-2021")
JUL_2020 = Schedule(
    stt_sell_premium=0.0005, stt_exercise_intrinsic=0.00125, exchange_txn_premium=0.0005,
    ipft_premium=0.000000001, sebi_turnover=0.0000005,
    cites={
        "stt_sell_premium": "Finance Act 2016 (NSE/FATAX/32385): 0.05% of premium from 1-Jun-2016, "
                            "the rate Finance Act 2023 s.174 replaced",
        "stt_exercise_intrinsic": "Finance (No. 2) Act 2004 s.98 entry 4(b): 0.125%, the rate Finance "
                                  "Act 2026 (4 of 2026) s.159(ii) replaced from 1-Apr-2026; Finance "
                                  "Acts 2020, 2022, 2023 and 2025 and Finance (No. 2) Act 2024 leave "
                                  "entry 4(b) as it was; on intrinsic value from 1-Sep-2019 by Finance "
                                  "(No. 2) Act 2019 (23 of 2019) s.203",
        "exchange_txn_premium": "NSE/FA/34601: Rs 50 per lakh of premium (Rs 3-100 Cr slab) from 1-Apr-2017",
        "ipft_premium": "NSE/FA/56129: Rs 0.01 per crore of premium until 31-Mar-2023",
        "sebi_turnover": "SEBI/LAD-NRO/GN/2020/011 (NSE/FA/44514): half of Rs 10 per crore, "
                         "1-Jun-2020 to 31-Mar-2021",
        "stamp_duty_buy": "Finance Act 2019 (7 of 2019) s.21(v), Indian Stamp Act Sch. I art. 56A(d)(ii): "
                          "0.003% of premium, buyer; in force 1-Jul-2020 (S.O. 1226(E), 30-Mar-2020, "
                          "under s.11)",
        "gst": "Notification 8/2017-Integrated Tax (Rate), heading 9971 item (vii): 18% from 1-Jul-2017",
    },
)
JAN_2021 = replace(JUL_2020, exchange_txn_premium=0.00053, cites={
    **JUL_2020.cites,
    "exchange_txn_premium": "NSE/FA/46730: Rs 53 per lakh of premium (Rs 3-100 Cr slab) from 1-Jan-2021"})
APR_2021 = replace(JAN_2021, sebi_turnover=0.000001,
                   cites={**JAN_2021.cites, "sebi_turnover": _SEBI_2019})
APR_2023 = replace(APR_2021, stt_sell_premium=0.000625, exchange_txn_premium=0.0005,
                   ipft_premium=0.000005, cites={
    **APR_2021.cites,
    "stt_sell_premium": "Finance Act 2023 s.174 (NSE/FATAX/56235): 0.0625% of premium from 1-Apr-2023 "
                        "to 30-Sep-2024 (Finance (No. 2) Act 2024 s.162)",
    "exchange_txn_premium": "NSE/FA/56129: Rs 50 per lakh of premium (Rs 3-100 Cr slab) from 1-Apr-2023",
    "ipft_premium": "NSE/FA/56129: Rs 50 per crore of premium from 1-Apr-2023"})

UNTIL_MARCH_2026 = Schedule(stt_sell_premium=0.001, stt_exercise_intrinsic=0.00125,
                            exchange_txn_premium=0.0003503, ipft_premium=0.000005)
FROM_APRIL_2026 = Schedule(stt_sell_premium=0.0015, stt_exercise_intrinsic=0.0015,
                           exchange_txn_premium=0.000355299, ipft_premium=0.000000001)
NEW_RATES_FROM = date(2026, 4, 1)
DATED = ((date(2020, 7, 1), JUL_2020), (date(2021, 1, 1), JAN_2021), (date(2021, 4, 1), APR_2021),
         (date(2023, 4, 1), APR_2023), (date(2024, 10, 1), UNTIL_MARCH_2026),
         (NEW_RATES_FROM, FROM_APRIL_2026))
SOURCED_FROM = DATED[0][0]


def schedule_on(day: date | None = None, strict: bool = False) -> Schedule:
    """Rates in force on `day`; today's when no day is given.

    `strict` takes the dated schedule and raises for a day before it; otherwise
    every day before April 2026 is charged at the October 2024 rates.
    """
    if day is None:
        return FROM_APRIL_2026
    if isinstance(day, datetime):
        day = day.date()
    if not strict:
        return FROM_APRIL_2026 if day >= NEW_RATES_FROM else UNTIL_MARCH_2026
    if day < SOURCED_FROM:
        raise ValueError(f"no sourced cost schedule for {day}; "
                         f"rates are sourced from {SOURCED_FROM} on")
    return next(s for start, s in reversed(DATED) if day >= start)


@dataclass
class Fill:
    """One executed leg."""
    side: str          # BUY or SELL
    premium: float     # per unit
    quantity: int      # units, not lots
    intrinsic: float = 0.0   # per unit, only if allowed to expire ITM


@dataclass
class CostBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange: float = 0.0
    ipft: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    gst: float = 0.0

    @property
    def total(self) -> float:
        return (self.brokerage + self.stt + self.exchange + self.ipft
                + self.sebi + self.stamp + self.gst)

    def as_pct_of(self, notional: float) -> float:
        return self.total / notional if notional else float("nan")


def cost_of(fills: list[Fill], on: date | None = None, strict: bool = False) -> CostBreakdown:
    """Charge a list of legs executed on one day. One brokerage per leg, always."""
    r = schedule_on(on, strict)
    c = CostBreakdown()
    for f in fills:
        turnover = f.premium * f.quantity
        c.brokerage += r.brokerage_per_order
        c.exchange += r.exchange_txn_premium * turnover
        c.ipft += r.ipft_premium * turnover
        c.sebi += r.sebi_turnover * turnover
        if f.side.upper() == "SELL":
            c.stt += r.stt_sell_premium * turnover
        else:
            c.stamp += r.stamp_duty_buy * turnover
        if f.intrinsic > 0:
            # The one that ruins people. Charged on settlement value, not on
            # what the option cost, and only on longs left to expire ITM.
            c.stt += r.stt_exercise_intrinsic * f.intrinsic * f.quantity
    c.gst = r.gst * (c.brokerage + c.exchange + c.ipft + c.sebi)
    return c


def round_trip(legs: list[Fill], on: date | None = None) -> CostBreakdown:
    """Open and close: every leg is executed twice, so charges double."""
    closing = [Fill(side="BUY" if f.side.upper() == "SELL" else "SELL",
                    premium=f.premium, quantity=f.quantity) for f in legs]
    opened, closed = cost_of(legs, on), cost_of(closing, on)
    return CostBreakdown(
        brokerage=opened.brokerage + closed.brokerage,
        stt=opened.stt + closed.stt,
        exchange=opened.exchange + closed.exchange,
        ipft=opened.ipft + closed.ipft,
        sebi=opened.sebi + closed.sebi,
        stamp=opened.stamp + closed.stamp,
        gst=opened.gst + closed.gst,
    )


def breakeven_edge(legs: list[Fill], on: date | None = None) -> float:
    """How much gross edge, in premium terms, a structure needs to clear costs.

    Quote every backtest net of this. A strategy whose edge is smaller than
    its cost stack is not a small winner, it is a loser.
    """
    credit = sum(f.premium * f.quantity for f in legs if f.side.upper() == "SELL")
    return round_trip(legs, on).total / credit if credit else float("nan")
