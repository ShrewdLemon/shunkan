"""The Indian F&O cost stack.

These exist because understating cost is the same class of error as
fabricating a price: both make an unprofitable strategy look fine.
"""

from __future__ import annotations

import re
from datetime import date

import pandas as pd
import pytest

from shunkan.backtest.costs import (
    FROM_APRIL_2026,
    UNTIL_MARCH_2026,
    Fill,
    breakeven_edge,
    cost_of,
    round_trip,
    schedule_on,
)

LOT = 65


def straddle(lots=1, premium=59.75):
    q = LOT * lots
    return [Fill("SELL", premium, q), Fill("SELL", premium, q)]


def condor(lots=1):
    q = LOT * lots
    return [Fill("SELL", 40, q), Fill("BUY", 15, q),
            Fill("SELL", 40, q), Fill("BUY", 15, q)]


def test_brokerage_is_flat_per_order_not_a_percentage():
    """Zerodha's 'Rs 20 or 0.03%, whichever is lower' is the EQUITY INTRADAY
    rule. Applying it to F&O turns a Rs 20 charge into Rs 1.17 on a one-lot
    leg and quietly makes every small structure look viable."""
    small = cost_of([Fill("SELL", 1.0, LOT)])
    large = cost_of([Fill("SELL", 500.0, LOT)])
    assert small.brokerage == large.brokerage == 20.0


def test_flat_brokerage_punishes_small_multi_leg_structures():
    """The finding that matters: 'the strategy works, just size down' is
    backwards in Indian options. Eight fixed charges do not shrink."""
    one = 100 * round_trip(condor(1)).total / (50 * LOT * 1)
    fifty = 100 * round_trip(condor(50)).total / (50 * LOT * 50)
    assert one > 5.0            # over 5% of credit at one lot
    assert fifty < 1.0          # under 1% at fifty
    assert one > 8 * fifty      # and the gap is an order of magnitude


def test_a_condor_costs_more_than_a_straddle_at_the_same_size():
    """Four legs, eight orders, twice the fixed charge."""
    assert round_trip(condor(5)).brokerage == 2 * round_trip(straddle(5)).brokerage


def test_stt_falls_on_the_sell_side_only():
    sell = cost_of([Fill("SELL", 100.0, LOT)])
    buy = cost_of([Fill("BUY", 100.0, LOT)])
    assert sell.stt > 0 and buy.stt == 0
    assert buy.stamp > 0 and sell.stamp == 0     # stamp is the mirror image


def test_exercise_stt_is_charged_on_intrinsic_not_premium():
    """The line that ruins people. A long option left to expire ITM is taxed
    on settlement value, which can dwarf what the option cost."""
    premium_paid = 5.0 * LOT                      # Rs 325 for the option
    closed = cost_of([Fill("BUY", 5.0, LOT)])
    expired_itm = cost_of([Fill("BUY", 5.0, LOT, intrinsic=500.0)])

    assert closed.stt == 0                        # buying incurs no STT
    # Rs 40.63 of tax on an option that cost Rs 325: 12.5% of the premium,
    # levied because it was allowed to expire rather than sold.
    assert expired_itm.stt / premium_paid > 0.10
    assert expired_itm.total > closed.total + 0.10 * premium_paid


def test_breakeven_edge_is_quoted_as_a_fraction_of_credit():
    """Every backtest should be quoted net of this number."""
    assert breakeven_edge(condor(1)) > breakeven_edge(condor(50))
    assert 0 < breakeven_edge(straddle(10)) < 0.01


def test_gst_applies_to_brokerage_and_charges_not_to_stt():
    c = cost_of(straddle(1))
    assert c.gst == pytest.approx(0.18 * (c.brokerage + c.exchange + c.ipft + c.sebi))


def test_rates_follow_the_trade_date():
    assert schedule_on(date(2026, 3, 31)) is UNTIL_MARCH_2026
    assert schedule_on(date(2026, 4, 1)) is FROM_APRIL_2026
    assert schedule_on(pd.Timestamp("2026-04-01 15:30")) is FROM_APRIL_2026
    assert schedule_on(None) is FROM_APRIL_2026


def test_april_2026_stt_hike():
    """NSE's STT table, from 1 April 2026: option sale 0.10% -> 0.15% of premium, exercise 0.125% -> 0.15% of intrinsic."""
    sell = [Fill("SELL", 100.0, LOT)]
    assert cost_of(sell, on=date(2026, 3, 31)).stt == pytest.approx(6.50)
    assert cost_of(sell, on=date(2026, 4, 1)).stt == pytest.approx(9.75)
    held = [Fill("BUY", 5.0, LOT, intrinsic=100.0)]
    assert cost_of(held, on=date(2026, 3, 31)).stt == pytest.approx(8.125)
    assert cost_of(held, on=date(2026, 4, 1)).stt == pytest.approx(9.75)


def test_exchange_outflow_is_3553_per_crore_of_premium_in_both_periods():
    """NSE/FA/73061 moved Rs 49.99 of the IPFT levy into the transaction charge from 1 March 2026."""
    for s in (UNTIL_MARCH_2026, FROM_APRIL_2026):
        assert (s.exchange_txn_premium + s.ipft_premium) * 1e7 == pytest.approx(3553)


def test_strict_refuses_a_day_before_the_first_sourced_schedule():
    with pytest.raises(ValueError, match="2020-06-30.*2020-07-01"):
        schedule_on(date(2020, 6, 30), strict=True)
    with pytest.raises(ValueError, match="2019-02-14.*2020-07-01"):
        cost_of(straddle(1), on=pd.Timestamp("2019-02-14 15:30"), strict=True)


SELL, BUY = [Fill("SELL", 100.0, LOT)], [Fill("BUY", 100.0, LOT)]


@pytest.mark.parametrize("day, stt, exchange, ipft, sebi", [
    (date(2020, 7, 1), 3.25, 3.25, 6500e-9, 6500 * 5e-7),
    (date(2020, 12, 31), 3.25, 3.25, 6500e-9, 6500 * 5e-7),
    (date(2021, 1, 1), 3.25, 3.445, 6500e-9, 6500 * 5e-7),
    (date(2021, 3, 31), 3.25, 3.445, 6500e-9, 6500 * 5e-7),
    (date(2021, 4, 1), 3.25, 3.445, 6500e-9, 6500 * 1e-6),
    (date(2023, 3, 31), 3.25, 3.445, 6500e-9, 6500 * 1e-6),
    (date(2023, 4, 1), 4.0625, 3.25, 0.0325, 6500 * 1e-6),
    (date(2024, 9, 30), 4.0625, 3.25, 0.0325, 6500 * 1e-6),
])
def test_strict_charges_2020_to_2024_at_the_dated_rates(day, stt, exchange, ipft, sebi):
    """STT: Finance Act 2016 / 2023 s.174. NSE: FA/34601, FA/46730, FA/56129. SEBI: GN/2019/03, GN/2020/011."""
    c = cost_of(SELL, on=day, strict=True)
    assert (c.stt, c.exchange, c.ipft, c.sebi) == pytest.approx((stt, exchange, ipft, sebi))
    assert c.gst == pytest.approx(0.18 * (20 + exchange + ipft + sebi))
    assert cost_of(BUY, on=day, strict=True).stamp == pytest.approx(0.195)
    held = [Fill("BUY", 5.0, LOT, intrinsic=100.0)]
    assert cost_of(held, on=day, strict=True).stt == pytest.approx(8.125)


def test_every_dated_rate_names_its_document_and_date():
    rates = {"stt_sell_premium", "stt_exercise_intrinsic", "exchange_txn_premium",
             "ipft_premium", "sebi_turnover", "stamp_duty_buy", "gst"}
    days = [date(2020, 7, 1), date(2021, 1, 1), date(2021, 4, 1), date(2023, 4, 1)]
    for day in days:
        cites = schedule_on(day, strict=True).cites
        assert set(cites) == rates, day
        for name, cite in cites.items():
            assert re.search(r"\d{1,2}-[A-Z][a-z]{2}-20\d\d", cite), (day, name)


def test_statute_cites_name_the_enacted_text_not_a_bill():
    from shunkan.algo.charges import DATED_RATES

    for _, _, cites in DATED_RATES:
        assert not any("Bill" in c or "G.S.R. 226" in c for c in cites.values())
        if "stamp_future_buy" in cites:
            assert "Finance Act 2019 (7 of 2019) s.21(v)" in cites["stamp_future_buy"]
    for day in (date(2020, 7, 1), date(2023, 4, 1)):
        cites = schedule_on(day, strict=True).cites
        assert "Finance Act 2019 (7 of 2019) s.21(v)" in cites["stamp_duty_buy"]
        assert "S.O. 1226(E), 30-Mar-2020" in cites["stamp_duty_buy"]
        assert "Finance Act 2026 (4 of 2026) s.159(ii)" in cites["stt_exercise_intrinsic"]
        assert "Finance (No. 2) Act 2019 (23 of 2019) s.203" in cites["stt_exercise_intrinsic"]


def test_the_default_lookup_keeps_charging_2020_to_2024_as_before():
    for day in (date(2020, 7, 1), date(2022, 6, 1), date(2024, 9, 30)):
        assert schedule_on(day) is UNTIL_MARCH_2026
        assert cost_of(condor(3), on=day) == cost_of(condor(3), on=date(2025, 1, 2))


def test_strict_leaves_covered_days_and_the_default_unchanged():
    assert schedule_on(date(2024, 10, 1), strict=True) is UNTIL_MARCH_2026
    assert schedule_on(date(2026, 4, 1), strict=True) is FROM_APRIL_2026
    assert schedule_on(None, strict=True) is FROM_APRIL_2026
    day = date(2025, 1, 2)
    assert cost_of(condor(3), on=day, strict=True) == cost_of(condor(3), on=day)
    assert schedule_on(date(2019, 2, 14)) is UNTIL_MARCH_2026
