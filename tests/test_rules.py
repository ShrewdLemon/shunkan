import json
from datetime import date
from pathlib import Path

import pytest

from shunkan.backtest import costs
from shunkan.markets import rules

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / ".superpowers" / "sdd" / "lab-stage3"
FIXTURE = Path(__file__).parent / "fixtures" / "nse_index_expiries.json"
KEEP = ("family", "instrument", "rule", "effective_from", "value", "previous_value", "note",
        "source_title", "source_url", "source_kind", "verified")


def _rate(key, day, market="NSE"):
    return rules.current(market, key, day)["rate"]


@pytest.mark.parametrize("market,name,n", [("NSE", "india_rules.json", 175), ("US", "us_rules.json", 149)])
def test_every_research_row_is_kept_with_its_source(market, name, n):
    rows = [r for r in rules.rows(market) if r["origin"] == "research"]
    assert len(rows) == n
    p = RESEARCH / name
    if not p.exists():
        pytest.skip("research rows are not in this checkout")
    raw = json.loads(p.read_text())["rows"]
    have = {tuple(json.dumps(r.get(k)) for k in KEEP) for r in rows}
    assert {tuple(json.dumps(r.get(k)) for k in KEEP) for r in raw} == have


def test_unverified_and_secondary_rows_stay_flagged():
    for market in ("NSE", "US"):
        for r in rules.rows(market):
            assert ("unverified" in r["flags"]) == (not r["verified"])
            assert ("secondary source" in r["flags"]) == (r["source_kind"] != "primary")
    ids = {r["id"]: r for r in rules.rows("NSE")}
    assert any("conflict with IN-162" in f for f in ids["IN-053"]["flags"])


def test_futures_and_options_stt_by_trade_date():
    assert _rate("stt:index_futures", "2023-06-15") == 0.000125
    assert _rate("stt:index_options", "2023-06-15") == 0.000625
    assert _rate("stt:index_futures", "2026-05-15") == 0.0005
    assert _rate("stt:index_options", "2026-05-15") == 0.0015
    assert _rate("stt:index_futures", "2023-03-31") == 0.0001
    on = rules.on("NSE", "2026-05-15", family="stt")
    assert {r["keys"][0]: r["rate"] for r in on}["stt:index_futures"] == 0.0005


def test_waivers_lapse_and_unimplemented_rows_never_apply():
    assert _rate("txn:waiver:FINNIFTY", "2022-06-01") == 0.0
    assert rules.current("NSE", "txn:waiver:MIDCPNIFTY", "2023-10-02") is None
    assert rules.expiry_weekday("NSE", "NIFTY", "weekly", "2025-05-01")[0] == 3
    assert all("not implemented" not in r["flags"] for r in rules.on("NSE", "2025-05-01"))
    assert rules.on("NSE", "2025-05-01", instrument="BANKNIFTY")


def test_registry_matches_the_dated_option_costs_except_where_reported():
    """backtest/costs.py and the registry agree on option STT and on exchange
    charge plus IPFT (March 2026 moved one into the other, total unchanged) on
    every month-start from Jul-2020, except Apr-Sep 2024, where
    NSE/FA/61137 cut the options slab to Rs 49.50/lakh and costs.py still
    charges Rs 50 (reported, not changed here)."""
    off = []
    for y in range(2020, 2027):
        for m in range(1, 13):
            d = date(y, m, 3)
            if d < date(2020, 7, 1) or d > date(2026, 11, 1):
                continue
            s = costs.schedule_on(d, strict=True)
            reg = (_rate("stt:index_options", d),
                   _rate("txn:index_options", d) + _rate("ipft:index_options", d))
            mine = (s.stt_sell_premium, s.exchange_txn_premium + s.ipft_premium)
            if any(abs(a - b) > 1e-12 for a, b in zip(reg, mine)):
                off.append(f"{d:%Y-%m}")
    assert off == [f"2024-{m:02d}" for m in range(4, 10)]


def test_nifty_expiries_by_rule_and_in_the_exchange_files():
    aug, row = rules.expected_expiry("NSE", "NIFTY", "monthly", "2025-08-01")
    sep, _ = rules.expected_expiry("NSE", "NIFTY", "monthly", "2025-09-01")
    assert aug == date(2025, 8, 28) and aug.weekday() == 3 and row["id"] == "IN-087"
    assert sep == date(2025, 9, 30) and sep.weekday() == 1
    files = {(s, e) for k, s, e, f, l, _ in json.loads(FIXTURE.read_text())["rows"] if k == "FUTIDX"}
    assert ("NIFTY", "2025-08-28") in files and ("NIFTY", "2025-09-30") in files


def test_holiday_shifts_match_the_files():
    assert rules.expected_expiry("NSE", "NIFTY", "monthly", "2026-03-10")[0] == date(2026, 3, 30)
    assert rules.expected_expiry("NSE", "NIFTY", "weekly", "2019-03-21")[0] == date(2019, 3, 20)
    assert rules.expected_expiry("NSE", "NIFTY", "weekly", "2025-10-21")[0] == date(2025, 10, 20)
    files = {e for k, s, e, f, l, _ in json.loads(FIXTURE.read_text())["rows"] if s == "NIFTY"}
    assert {"2026-03-30", "2019-03-20", "2025-10-20", "2021-11-03"} <= files


def test_store_against_rules_disagreements_are_exactly_the_reported_ones():
    rows = json.loads(FIXTURE.read_text())["rows"]
    got = rules.check_expiries("NSE", [(k, s, e, f, l) for k, s, e, f, l, _ in rows], "2026-11-25")
    assert got["checked"] == 1204 and got["agree"] == 1196
    inside = sorted((d["symbol"], d["expiry"]) for d in got["disagree"] if not d["beyond_calendar"])
    assert inside == [("MIDCPNIFTY", "2023-06-27"), ("MIDCPNIFTY", "2024-01-22")]
    beyond = {d["expiry"] for d in got["disagree"] if d["beyond_calendar"]}
    assert beyond == {"2027-01-25", "2029-12-24"}
    assert [(m["symbol"], m["month"]) for m in got["missing_monthly"]] == [("MIDCPNIFTY", "2023-06")]
    assert set(got["no_rule"]) == {"NIFTYIT", "NIFTYFPI"}
    assert any(r["symbol"] == "NIFTY" and r["expiry"] == "2025-09-25" for r in got["redated"])
    lots = rules.check_lots("NSE", [(s, e, f, n) for k, s, e, f, l, n in rows
                                    if k == "FUTIDX" and n is not None])
    assert {d["expiry"] for d in lots["disagree"]} == {"2025-01-30"}
    assert lots["agree"] == lots["checked"] - 4


def test_us_section_31_rates_by_charge_date():
    assert _rate("sec31", "2025-06-10", "US") == 0.0
    assert _rate("sec31", "2026-05-12", "US") == pytest.approx(20.60e-6)
    assert _rate("sec31", "2024-05-22", "US") == pytest.approx(27.80e-6)
    assert rules.current("US", "settlement:US", "2024-05-24")["settle_days"] == 2
    assert rules.current("US", "settlement:US", "2024-05-28")["settle_days"] == 1
    assert rules.current("US", "taf:equity", "2026-11-02")["rate"] == 0.0
    assert rules.current("US", "taf:equity", "2026-06-01")["cap"] == 9.79


def test_regime_events():
    india = [e["date"] for e in rules.events("NSE", "2020-01-01", "2026-12-31")]
    assert {"2024-11-20", "2025-02-01", "2025-09-01", "2026-04-01"} <= set(india)
    assert "2026-04-01" not in [e["date"] for e in rules.events("NSE", end="2026-03-31")]
    us = [e["date"] for e in rules.events("US", "2020-01-01")]
    assert "2024-05-28" in us and "2025-05-14" in us
    assert rules.events("CRYPTO") == [] and rules.registry("LSE") is None


def test_trading_calendars():
    assert rules.closed("NSE", "2026-05-01") == "Maharashtra Day"
    assert rules.closed("NSE", "2021-03-30") is None
    assert "Muhurat" in rules.closed("NSE", "2025-10-21")
    assert rules.closed("NSE", "2025-02-01") is None and rules.closed("NSE", "2025-02-02") == "weekend"
    assert rules.closed("NSE", "2016-01-26") is None and not rules.covers("NSE", "2016-01-26")
    assert rules.closed("US", "2024-03-29") == "Good Friday"
    assert rules.closed("US", "2022-12-26") == "Christmas Day"
    assert rules.closed("US", "2021-12-31") is None
    assert rules.closed("US", "2025-01-09") == "President Carter mourning"
    assert rules.closed("US", "2021-06-18") is None and rules.closed("US", "2027-06-18") == "Juneteenth"
    assert rules.add_sessions("US", "2026-04-02", 1) == date(2026, 4, 6)
