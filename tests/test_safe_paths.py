"""Symbol-built file names carry nothing Windows refuses, and old stores stay readable."""

from __future__ import annotations

from datetime import date

import pandas as pd

from shunkan._paths import legacy, safe_name
from shunkan.store.store import Bar, HistoryArchive, TickStore

WINDOWS_BAD = set('<>:"/\\|?*')


def test_safe_name_maps_risky_characters():
    for raw in ("US:AAPL", "BRK/B", "^NSEI", "EURUSD=X", 'a<b>c"d|e?f*g\\h', "X. "):
        out = safe_name(raw)
        assert not WINDOWS_BAD & set(out) and "^" not in out and "=" not in out
        assert not out.endswith((".", " "))
    assert safe_name("M&M") == "M&M"
    assert safe_name("BAJAJ-AUTO") == "BAJAJ-AUTO"
    assert safe_name("CON") == "CON_" and safe_name("nul.x") == "nul.x_"


def test_history_store_keeps_its_old_file_names(tmp_path):
    hs = HistoryArchive(tmp_path)
    assert hs._path("^NSEI").name == "_NSEI.parquet"
    assert hs._path("US:AAPL").name == "US_AAPL.parquet"
    assert hs._path("EURUSD=X").name == "EURUSD_X.parquet"


def test_legacy_reads_a_raw_name_only_when_the_safe_one_is_absent(tmp_path):
    assert legacy(tmp_path, "^NSEI") == tmp_path / "_NSEI"
    (tmp_path / "^NSEI").mkdir()
    assert legacy(tmp_path, "^NSEI") == tmp_path / "^NSEI"
    (tmp_path / "_NSEI").mkdir()
    assert legacy(tmp_path, "^NSEI") == tmp_path / "_NSEI"
    assert legacy(tmp_path, "BRK/B") == tmp_path / "BRK_B"
    assert legacy(tmp_path, "US:AAPL") == tmp_path / "US_AAPL"


def test_bar_store_round_trips_a_qualified_symbol_without_a_colon_on_disk(tmp_path):
    bs = TickStore(tmp_path)
    bs.write_bars([Bar(symbol="US:AAPL", minute=int(pd.Timestamp.now().timestamp() // 60), open=1, high=2, low=0.5, close=1.5, volume=10)])
    dirs = [p.name for p in (tmp_path / "bars1m").iterdir()]
    assert dirs == ["US_AAPL"]
    got = bs.read_bars("US:AAPL")
    assert got is not None and float(got["close"].iloc[-1]) == 1.5
    assert bs.read_bars("US:AAPL", date(2000, 1, 3)) is None
