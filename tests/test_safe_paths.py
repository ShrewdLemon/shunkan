"""Symbol-built file names carry nothing Windows refuses, and old stores stay readable."""

from __future__ import annotations

import ntpath
import os
from datetime import date

import pandas as pd
import pytest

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
    assert safe_name("CON") == "CON_" and safe_name("nul.x") == "nul_.x"
    assert safe_name("PRN.NS") == "PRN_.NS" and safe_name("CON.DE") == "CON_.DE"


@pytest.mark.skipif(not hasattr(ntpath, "isreserved"), reason="ntpath.isreserved is 3.13+")
def test_no_safe_name_is_a_windows_device():
    names = ["CON", "nul.x", "PRN.NS", "CON.DE", "AUX.BO", "nul .txt", "NUL ", "CONIN$", "CONOUT$",
             "COM1", "lpt9.x", "COM\u00b9", "LPT\u00b3.y", "US:CON", "^PRN"]
    assert [n for n in names if ntpath.isreserved(safe_name(n) + ".parquet")] == []
    assert safe_name(safe_name("PRN.NS")) == safe_name("PRN.NS")


def test_history_store_keeps_its_old_file_names(tmp_path):
    hs = HistoryArchive(tmp_path)
    assert hs._path("^NSEI").name == "_NSEI.parquet"
    assert hs._path("US:AAPL").name == "US_AAPL.parquet"
    assert hs._path("EURUSD=X").name == "EURUSD_X.parquet"
    assert hs._path("CON.DE").name == "CON_.DE.parquet"


@pytest.mark.skipif(os.name == "nt", reason="Windows never wrote a device name")
def test_a_history_file_under_its_old_device_name_still_reads(tmp_path):
    hs = HistoryArchive(tmp_path)
    hs.root.mkdir(parents=True)
    old = pd.DataFrame({"date": pd.to_datetime(["2026-11-02", "2026-11-03"]), "open": 1.0, "high": 2.0,
                        "low": 0.5, "close": [1.5, 1.6], "volume": 10.0, "source": "yahoo"})
    old.to_parquet(hs.root / "CON.DE.parquet", index=False)
    assert hs._path("CON.DE").name == "CON.DE.parquet"
    got = hs.read("CON.DE")
    assert got is not None and float(got["close"].iloc[-1]) == 1.6


def test_legacy_reads_a_raw_name_only_when_the_safe_one_is_absent(tmp_path):
    assert legacy(tmp_path, "^NSEI") == tmp_path / "_NSEI"
    (tmp_path / "^NSEI").mkdir()
    assert legacy(tmp_path, "^NSEI") == tmp_path / "^NSEI"
    (tmp_path / "_NSEI").mkdir()
    assert legacy(tmp_path, "^NSEI") == tmp_path / "_NSEI"
    assert legacy(tmp_path, "BRK/B") == tmp_path / "BRK_B"
    assert legacy(tmp_path, "US:AAPL") == tmp_path / "US_AAPL"


def test_windows_never_probes_a_raw_device_name(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import shunkan._paths as paths

    probed = []
    monkeypatch.setattr(paths, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(paths.Path, "exists", lambda self: probed.append(self.name) or False)
    assert legacy(tmp_path, "PRN.NS", ".parquet") == tmp_path / "PRN_.NS.parquet"
    assert probed == ["PRN_.NS.parquet"]


def test_bar_store_round_trips_a_qualified_symbol_without_a_colon_on_disk(tmp_path):
    bs = TickStore(tmp_path)
    bs.write_bars([Bar(symbol="US:AAPL", minute=int(pd.Timestamp.now().timestamp() // 60), open=1, high=2, low=0.5, close=1.5, volume=10)])
    dirs = [p.name for p in (tmp_path / "bars1m").iterdir()]
    assert dirs == ["US_AAPL"]
    got = bs.read_bars("US:AAPL")
    assert got is not None and float(got["close"].iloc[-1]) == 1.5
    assert bs.read_bars("US:AAPL", date(2000, 1, 3)) is None
